# av1an helper refactoring and CLI simplification

Status: implemented, 2026-10-08. Both script entry points now call `av1an_helper_core`. The four command interfaces, grouped immutable options/requests, read-only planning, explicit workflows/results, and atomic versioned workdir manifests are implemented. Existing commands and old-workdir reuse remain supported.

Implementation completed in the stages below. The extraction checkpoint passed all 106 original tests with real dependencies. Final verification adds 15 unit contracts and 6 integration workflows; results are recorded in `test-results.json`. Source/test/documentation backups were saved before editing in `/private/tmp/av1an-helper-refactor-baseline`.

Follow-up troubleshooting removed subtitle/attachment sampling from Matroska-to-Matroska audio preflights, retained FFmpeg preflight diagnostics, and added one unit regression plus two real integration regressions for sparse auxiliary streams and incompatible subtitle container changes. Final media still retains and verifies its auxiliary streams. The latest validation covers 130 cases.

Use a small standard-library-only package with both existing script entry points. Introduce command-specific requests and validation, remove redundant CLI choices, and save the settings needed to reuse a failed run. First extract the implementation with behavior preserved; then change the CLI in independently testable steps.

## Baseline and constraints

The original helper had 1,713 lines, 33 user option definitions plus help, and one frozen `Config` with 27 fields. `av1an_helper2.py` was an identical second copy. The table describes those original responsibilities and links to their current owners. Python 3.10+ and no third-party Python dependencies remain requirements.

| Original responsibility (current owner) | Why it needed a boundary |
|---|---|
| [`make_parser()` and `get_config()`](/Users/jacksonnovak/Documents/ChatGPT/av1an_helper/av1an_helper_core/cli.py:40) | Parse every operation into the same object; rate, audio, and path checks contain recovery and analysis exceptions. |
| [`plan_jobs()`](/Users/jacksonnovak/Documents/ChatGPT/av1an_helper/av1an_helper_core/planning.py:107) | Infers file/directory intent, discovers inputs, protects all destinations, clones argparse namespaces, and invokes per-file configuration validation. |
| [`dependencies()` and encoder parameters](/Users/jacksonnovak/Documents/ChatGPT/av1an_helper/av1an_helper_core/tools.py:17) | Executable discovery, capability probes, encoder policy, grain checks, and muxer selection share configuration switches. |
| [`check_resume()`](/Users/jacksonnovak/Documents/ChatGPT/av1an_helper/av1an_helper_core/retained.py:14) | Compares retained chunks against settings the user must manually reproduce. It supports completed-chunk concatenation only. |
| [`captured()`](/Users/jacksonnovak/Documents/ChatGPT/av1an_helper/av1an_helper_core/processes.py:16), [`run_av1an()`](/Users/jacksonnovak/Documents/ChatGPT/av1an_helper/av1an_helper_core/processes.py:28), and [`stream_process()`](/Users/jacksonnovak/Documents/ChatGPT/av1an_helper/av1an_helper_core/processes.py:60) | Three subprocess paths have overlapping error, timeout, and cancellation responsibilities, with different output needs. |
| [VMAF implementation](/Users/jacksonnovak/Documents/ChatGPT/av1an_helper/av1an_helper_core/vmaf.py:22) | A substantial independent feature includes CPU detection, timing validation, statistics, reports, and a separate workflow. |
| [`encode_file()` and `main()`](/Users/jacksonnovak/Documents/ChatGPT/av1an_helper/av1an_helper_core/workflows.py:128) | Execute several workflows, change the effective input during track selection, print progress, manage cleanup, and summarize batches. |

Planning verified 44 helper and 16 VMAF unit tests. Implementation also ran the 46 original integrations and the new CLI/manifest suite. [`test-results.json`](/Users/jacksonnovak/Documents/ChatGPT/av1an_helper/test-results.json) records the latest full validation and package hashes.

## CLI design

Use four explicit commands for new examples. Existing invocations without a command continue through a dedicated legacy parser.

```text
av1an_helper.py encode INPUT (-o FILE | --output-dir DIR)
                         (--crf QUALITY | --video-bitrate KBPS) [options]
av1an_helper.py vmaf REFERENCE DISTORTED [options]
av1an_helper.py resume WORKDIR [-o FILE] [options]
av1an_helper.py recover WORKDIR [-o FILE] [options]
```

`encode` accepts an existing file or directory. `resume` retries concatenation of completed chunks. `recover` repairs and publishes an already assembled encode. The short reuse commands become available after the manifest implementation described below.

### Concrete examples

```sh
# One-pass quality; retain encoder, audio, and bit-depth defaults.
python3 av1an_helper.py encode input.mkv -o output.av1.mkv --crf 28

# Two-pass VBR; the rate-control argument determines the mode.
python3 av1an_helper.py encode input.mkv -o output.av1.mkv \
  --encoder libaom --video-bitrate 3000

# A directory batch using the settings from the current README example.
LC_ALL=C LANG=C python3 av1an_helper.py encode '/path/to/input videos' \
  --output-dir '/path/to/encoded videos' \
  --speed 3 --video-bitrate 1700 \
  --audio opus --audio-tracks 0 --audio-bitrate 240k --opus-remap-surround \
  --workers 7 --threads 2 --chunk-method bestsource

# Compare existing files without unrelated encoder options.
python3 av1an_helper.py vmaf original.mkv existing.av1.mkv --threads 14

# Reuse settings saved by a new helper run; choose a different muxer if needed.
python3 av1an_helper.py resume '/path/to/retained-workdir' --concat ffmpeg
python3 av1an_helper.py recover '/path/to/retained-workdir' -o repaired.av1.mkv
```

### Simplifications and compatibility mapping

| Existing option | New command interface | Compatibility / behavior |
|---|---|---|
| `-i`, `--input`, `--input-dir` | Positional `INPUT` for `encode`; positional reference/distorted paths for `vmaf` | Legacy options remain accepted in the legacy parser, including the explicit directory check. Input type is determined from the filesystem. |
| `-o`, `--output`, `--output-dir` | Keep `-o FILE` and `--output-dir DIR` | New syntax makes output intent explicit. Legacy `-o` retains existing directory and extensionless-path inference. A new directory containing a dot remains expressible with `--output-dir`. |
| `--mode`, `--crf`, `--video-bitrate` | Require exactly one of `--crf` and `--video-bitrate` for a fresh encode | Infer one-pass CRF or two-pass VBR. Legacy mode validation retains its existing behavior. No implicit quality default. |
| `--encoder`, `--speed` | Keep names, choices, and encoder-specific defaults | SVT remains the default. Preserve current bounds and installed-build capability checks. |
| `--pix-format` | `--bit-depth {8,10}`, default 10 | Map exactly to `yuv420p` / `yuv420p10le`. The legacy parser retains the original values. This remains YUV 4:2:0. |
| `--film-grain` | Keep `--film-grain 0..50` | Native encoder-specific levels retain their meaning; default stays off. |
| `--film-grain-denoise {0,1}` | Boolean `--grain-denoise` | Absence means off; enabling requires positive grain. Legacy 0/1 syntax retains its mapping. |
| `--audio`, `--audio-tracks`, `--audio-bitrate` | Keep these separate controls | Copy remains the default; selecting Opus is explicit. Audio indices remain zero-based and ordered. `--audio-tracks none` remains the single way to discard audio. |
| `--opus-remap-surround` | Keep as an advanced opt-in | Preserve the explicit speaker relabeling and channel-content checks. |
| `--workers` | Accept `auto` or a positive integer; also accept 0 as an alias for auto | Resolve auto to the existing av1an value 0. Keep worker count separate from encoder threads. |
| `--threads` | Keep encoder threads per worker on `encode`; libvmaf threads on `vmaf` | Command-specific help spells out the distinction. Do not replace workers and threads with one CPU-budget knob. |
| `--chunk-method`, `--concat` | Keep in advanced encoding/reuse help where applicable | Preserve explicit troubleshooting overrides and the current automatic choices. Recovery does not expose a chunk concatenation setting. |
| `--recursive`, `--output-format`, `--output-suffix`, `--fail-fast` | Keep as a batch help group | Preserve directory naming, discovery, ordering, pruning, and failure policy. Keep explicit output-directory naming controls. |
| `--vmaf` | Keep on `encode`, `resume`, and `recover` | Run analysis after publishing verified media. |
| `--vmaf-only` | `vmaf REFERENCE DISTORTED` | Legacy flag continues to work. New analysis commands reject encoder/audio options instead of silently accepting irrelevant settings. |
| `--vmaf-threads` | Keep for analysis attached to encoding/reuse; use `--threads` on `vmaf` | Attached auto preserves workers × encoder threads capped at available CPUs. Standalone auto uses available CPUs. Preserve legacy analysis-only resource settings in its adapter. |
| `--vmaf-log` | Keep on commands that run VMAF | Preserve report naming and collision checks; one custom log remains restricted to a single input. |
| `--recover-workdir`, `--resume-workdir` | `recover WORKDIR`, `resume WORKDIR` | New workdirs load saved settings. Old workdirs continue through the explicit legacy invocations. |
| `--dry-run`, `--overwrite`, `--keep-temp` | Keep on applicable commands | Dry runs write nothing. Standalone VMAF overwrite applies only to reports. Failed workdirs remain retained. |

Keep video bitrate in integer **kbps** and audio bitrate in **bits/s** with its existing suffix syntax. Spell out units in help and internal field names (`video_bitrate_kbps`, `audio_bitrate_bps`). Changing numeric units is a separate migration and should not accompany this refactor.

Do not infer Opus from an audio bitrate, automatically remap surround, invent cross-encoder quality presets, or enable grain/denoising/VMAF by default. These change output semantics rather than simplify syntax.

### Help and parsing

Root help introduces the four operations with one example each and explains that legacy `-i` / `-o` invocations remain supported. `encode --help` emphasizes output, rate control, encoder/speed, workers/threads, audio selection/bitrate, VMAF, dry run, and overwrite. It points to `encode --help-all` for batch, grain, muxer, and report options. Advanced options remain fully parsed and validated even when hidden from short help.

Show resolved defaults rather than contradictory entries such as “default 6” followed by argparse's “default None.” Each subcommand owns its relevant options. Use separate legacy parsing and normalization rather than rewriting arbitrary argv strings; a filename containing a command name or flag-like text must not trigger another workflow.

The first compatibility release retains valid legacy commands and their rejection behavior. For example, legacy `--video-bitrate` without `--mode vbr` still fails; the new `encode` command infers VBR. Do not schedule removal of old options in this work. Both script names execute the same implementation. Changing help text is expected; legacy exit behavior remains 0 for success, 1 for workflow/validation failure, 130 for interruption, and argparse's 2 for syntax errors.

## Package structure and responsibilities

Use a package name that does not conflict with the existing `av1an_helper.py` module imported by tests.

```text
av1an_helper.py                 # thin entry point
av1an_helper2.py                # compatibility entry point, same main()
av1an_helper_core/
    __init__.py
    cli.py                     # command parsers, help, dispatch
    legacy.py                  # legacy grammar and request normalization
    models.py                  # immutable options, requests, plans, results, errors
    planning.py                # discovery, naming, path validation, batch plans
    media.py                   # probes, audio selection, remux commands, verification
    encoders.py                # SVT/libaom validation and exact parameter builders
    tools.py                   # executable/capability discovery and CPU availability
    processes.py               # capture, inherited output, streaming, cancellation
    storage.py                 # workdir lifecycle, path identity, atomic publication
    retained.py                # manifest serialization and reuse-state validation
    grain.py                   # capability fixture, cache, signaling verification
    vmaf.py                    # comparisons, timelines, scores, statistics, reports
    workflows.py               # fresh encode, resume, recovery, analysis, batch results
test_av1an_helper.py
test_vmaf.py
test_cli.py
```

Keep functions and small dataclasses. Two known encoder backends need explicit policy functions, not a plugin framework or inheritance hierarchy. Split VMAF further only if its extracted responsibilities justify it. The layout is a responsibility map; avoid manufacturing tiny modules solely to hit a line-count target.

```mermaid
flowchart LR
    CLI[CLI and legacy adapter] --> Requests[Operation requests]
    Requests --> Planner[Input and destination planning]
    Planner --> Workflow[Per-file workflows]
    Workflow --> Media[Media and verification]
    Workflow --> Encoder[Encoder and grain policy]
    Workflow --> VMAF[VMAF analysis]
    Media --> Services[Processes, tools, storage]
    Encoder --> Services
    VMAF --> Services
```

### Configuration and planning

Replace the flat configuration incrementally with `VideoOptions`, `AudioOptions`, `ExecutionOptions`, `PublishOptions`, and optional `VmafOptions`. Represent rate control as `CrfQuality(Decimal)` or `TargetBitrate(kbps)`, so an encode cannot hold contradictory or missing rate controls.

Use distinct `EncodeRequest`, `VmafRequest`, `ResumeRequest`, and `RecoverRequest`. A VMAF request contains reference/distorted files and analysis/report settings; a recovery request has no fresh-encode rate requirement. A resume request resolves saved encoding settings before checking cached chunks.

The CLI constructs requests without accessing media. Planning reads the filesystem but creates nothing. It resolves file/directory outputs, validates shared options once, snapshots discovery, and protects all sources, outputs, and report paths before executing the first batch job. Per-file media validation stays in the workflow, preserving the current ability to continue after bad media in a batch.

An `EncodeJob` retains the original reference path/info and a separate prepared input path/info. Track selection produces an explicit selection mapping and derived input; it does not replace the meaning of the original input in the request. Preserve source and output audio ordering, dispositions, attachment hashes, and the reference used for VMAF.

Use typed views for fields actually consumed from ffprobe, while retaining raw metadata needed for preservation. Avoid an exhaustive rewrite of ffprobe's JSON schema during extraction.

### Execution and outcomes

Expose fresh encode, completed-chunk resume, completed-file recovery, and existing-file analysis as separate workflow functions. Share the common finalization, verification, publication, and optional analysis steps through ordinary functions.

Return a `JobResult` carrying exit status, failure stage, workdir, and whether media was published. This preserves the distinction between a failed encode and successful encoding followed by failed VMAF. Batch orchestration owns continue/fail-fast behavior, interruption, and the final summary; CLI presentation owns user-facing messages.

Centralize process-group termination, timeout/error handling, and command formatting. Retain three output modes: bounded diagnostic capture where needed, inherited av1an progress, and streamed VMAF/ffprobe output with both pipes drained. Do not force av1an's live progress through the VMAF parser or change timeout policies during extraction.

Centralize workdir retention and per-file publication. Own only newly created working directories; reuse workflows never clean up the retained source workdir. Media staging stays beside the destination, and reports are staged on their own destination filesystems. Preserve no-clobber hard-link publication and explicit replacement. Report publication remains atomic per file, with summary last; this does not promise an atomic transaction across three report files.

Dependency discovery stays operation-specific: analysis and recovery require FFmpeg/ffprobe; normal encoding uses the selected encoder and optional feature capabilities. Keep existing resume dependency checks initially. Removing its encoder-executable requirement needs a real av1an integration check, even though completed-chunk resume must invoke no video encoder.

## Saved workdir manifest

Short reuse commands require information that old workdirs do not reliably contain. Add a versioned `helper-state.json` to new encoding workdirs, with atomic updates as preparation and execution progress.

Record the original source, intended destination/container, resolved video/audio settings, exact encoder parameter tokens, selected-track mapping, prepared input path, cache path, resource/chunk settings, relevant executable identities, and lifecycle stage. Serialize `Decimal` quality as a string and preserve exact tokens: existing resume validation compares saved parameter lists, so numeric reformatting must not silently rewrite them.

Save source file identity/stat information and a probe signature as change-detection evidence, without claiming these prove byte-for-byte identity. Treat changed identity/settings as a refusal to reuse automatically. Store resolved paths before any subprocess changes its working directory.

Write the initial manifest before costly preflights/encoding and update it after selection and important completion steps. A failed/interrupted run leaves the last valid manifest. Dry runs create neither a workdir nor a manifest.

`resume WORKDIR` loads settings and the default destination, then performs the existing strict validation of `chunks.json`, `done.json`, exact video parameters, all completed chunk files/counts/sizes, cached audio, and original absolute cache location. `recover WORKDIR` loads the source/selection/audio expectations and requires a retained assembled `encoded.<container>` file. Neither operation accepts fresh quality, grain, or audio-transcode changes. Output override, overwrite, dry run, temp retention, and optional VMAF remain explicit; resume may override concat backend.

When a manifest is missing or has an unsupported version, provide an actionable legacy command and list the settings it requires. Existing workdirs remain usable with the existing `--resume-workdir` / `--recover-workdir` syntax; do not guess settings, demand an unavailable manifest from old runs, move cached workdirs, or interpret “resume” as support for incomplete chunks.

Preserve VMAF provenance: a manifest can retain original grain settings for reuse, but legacy recovery/analysis without trustworthy provenance continues reporting those settings as unknown.

## Implementation sequence

| Step | Concrete work | Completion gate |
|---|---|---|
| 1. Characterize behavior | Capture representative argv and final encoder tokens for both encoders, CRF/VBR, selection, grain, batch, resume, recovery, and VMAF. Add only missing behavioral cases. Replace the duplicate second script with a launcher to the current shared implementation. | Both script names behave identically; existing tests pass; outputs and defaults are unchanged. |
| 2. Extract independent code | Move process handling, storage/publication, executable/CPU detection, encoder policies, grain, and VMAF into the package in small changes. Keep the current configuration/parser initially. | No import cycles; command tokens, cancellation, no-write dry runs, report behavior, and required tools match baseline. Run affected real integrations for each boundary. |
| 3. Separate planning and workflows | Introduce grouped options and command-specific requests; remove argparse namespaces from job planning; separate original/prepared input; return structured results. Migrate tests to owning modules as each boundary moves. | Full legacy suite passes; audio lineage, all batch path checks, preserved media on analysis failure, and retained-workdir ownership remain correct. |
| 4. Save and load reuse state | Add versioned manifests and load/validate functions; retain legacy reuse paths. Add real completed-chunk and completed-file reuse checks. | Settings round-trip exactly; corrupt/unsupported state fails clearly; old workdirs still work; reuse invokes no video encoder and preserves retained artifacts. |
| 5. Add the simplified CLI | Introduce the four commands, mutually exclusive rate controls, bit-depth mapping, grain-denoise boolean, and focused help. Keep a dedicated legacy adapter. | Equivalent new/old commands yield equivalent encoder tokens and media/report behavior. New command scopes reject irrelevant options before creating files. |
| 6. Finish delivery | Make both scripts thin launchers, document the package layout and deployment, update README examples/options and the duplicate-copy note in VMAF_PLAN.md, and record fresh test results. | All existing 106 tests plus added contracts pass with real dependencies; both launchers work from another working directory with paths containing spaces. |

Steps 1–3 deliver the architectural refactor without requiring the new CLI. Step 4 supplies the prerequisite for short reuse commands. Step 5 supplies the user-facing simplification. Keep each step reviewable and do not combine mechanical moves with changes to encoder defaults or media preservation.

The repository began with no commits and untracked source files. A source/test/documentation backup and an independently tested extraction checkpoint were saved under `/private/tmp`; no media files were copied into either checkpoint. Git ignore rules exclude large media and derived distributions.

## Verification and acceptance

Retain the existing test scripts during migration. Move patches to the module that owns the patched dependency; re-exporting a function from the launcher does not make a patch of the launcher affect the function's original globals. Keep behavioral assertions intact and reduce any transitional compatibility facade after the tests move.

Run both unit suites after each implementation step:

```sh
python3 test_av1an_helper.py
python3 test_vmaf.py
test_cli.py
```

Run affected real workflows during extraction and both full integration suites for the final delivery:

```sh
python3 test_av1an_helper.py --integration
python3 test_vmaf.py --integration
python3 test_cli.py --integration
```

Add meaningful coverage for the new contracts: canonical/legacy command equivalence, rate-control conflicts, explicit file/directory intent, short/full help discoverability, command-scoped validation, manifest round trips and corrupt/versioned state, short reuse without encoder invocation, original-reference preservation through selection, and unchanged media on VMAF failure. Test both launcher filenames as subprocesses from outside the repository.

Required invariants throughout:

- Preserve encoder defaults, parameter ordering, one/two-pass mapping, and encoder-specific quality/speed limits.
- Preserve selected audio content/order/layout, explicit surround remapping, and subtitle/attachment/chapter/metadata checks.
- Preserve batch discovery/order/exclusions and all-source/all-output/report collision protection before execution.
- Keep dry runs free of directory, media, report, and manifest writes; retain failed workdirs and stop child process groups on interruption.
- Publish verified media before optional VMAF; preserve published media if analysis fails. Require complete timelines/scores and pooled-mean agreement before completed reports.
- Preserve all-frame VMAF, the current model/pixel-format policy, honest progress without invented running scores, and existing report filenames/statistic definitions.
- Preserve strict completed-chunk resume, exact saved settings/cache paths, and recovery without re-encoding or modifying retained artifacts.

Deployment ships the package directory alongside the two launchers, for example in one downloadable archive. Copying a launcher alone is no longer sufficient. A generated standalone distribution can be considered later if needed; it is not a prerequisite for the agreed package refactor.
