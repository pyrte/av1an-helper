# Contributing

Keep Python 3.10+ support and the standard-library-only runtime. Install the
external tools described in [README](README.md) for real media tests.

## Development workflow

Use a focused branch and keep structural changes separate from media behavior
changes. Preserve both launcher names, legacy command syntax, exit codes, saved
workdir validation, and safe output publication. Add a regression when correcting
observable behavior. Use synthetic media and temporary directories for tests.

## Validation

From the repository root:

```sh
python3 tools/test.py
python3 tools/test.py --integration
python3 tools/test.py --all
python3 tools/check-docs.py
```

The default runs units without requiring media executables. Integration runs need
av1an, FFmpeg/ffprobe with libvmaf, SvtAv1EncApp, aomenc, and mkvmerge. Grain tests
also need libdav1d with its grain option and AV1 `trace_headers`. See
[CI provisioning](tools/provision-integration.sh) for recorded versions.
A requested integration run must execute real tests; missing dependencies or
skipped cases make the unified runner fail.

The integration workflow runs on macOS with Homebrew formula recipes, dependency
recipes, and bottle checksums pinned to a recorded homebrew-core commit. The
hosted OS and Homebrew runtime remain runner-managed; this is not a fully frozen
OS image. Provisioning is restricted to ephemeral CI runners and does not reset
a developer’s Homebrew checkout. Linux receives unit coverage; full media
integration coverage is currently on macOS.

Reports go to ignored `test-output/` and include the source commit, tool versions,
counts, skips, failures, and duration. CI stores reports as artifacts. Historical
[validation snapshots](docs/archive/README.md) are evidence of earlier runs,
not a statement that the current checkout has passed.

Ordinary unittest discovery also works:

```sh
python3 -m unittest discover -s tests/unit -t .
python3 -m unittest discover -s tests/integration -t .
```

Use the unified runner for required integration validation because it checks
dependencies and treats skipped coverage as incomplete. Keep shared fixtures in
`tests/support/`; support classes must not contain collected test methods.

## Documentation and reports

README provides installation and quick examples. Detailed guides live under
`docs/`; completed design records belong in `docs/archive/`. Use relative local
links and keep examples aligned with `encode --help-all`. Avoid hardcoded current
test totals and machine-specific paths in maintained documentation.

Bug reports should include a reproducible command, helper commit, executable
versions, expected/actual behavior, and relevant retained diagnostics. Remove
personal paths or unrelated metadata before sharing logs.

## Releases

Create a version tag only after the full checks pass. The release workflow runs
validation, builds from that exact tag, and publishes the ZIP and SHA-256 checksum.
For a local build from an existing tag:

```sh
python3 tools/build-release.py --tag vX.Y.Z
```

Archives include both launchers, the whole runtime package, and maintained user
docs. Build twice to confirm matching checksums; generated archives belong in
ignored `dist/`, not source control. No initial release version or license is
chosen by the cleanup. Repository visibility remains unchanged.

The builder reads files from the tag’s Git tree, so dirty and untracked files
cannot enter a release. Entries use stable ordering, timestamps, and permissions.
Repeatability is checked within the same Python/compression environment.
Development and archive links in shipped Markdown point back to that exact tag
on GitHub; those files are not bundled with the runtime download.
