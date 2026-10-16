# Repository cleanup plan

Audit baseline: `cb92a06503a0bf1a9d7689f0212eba59e4060e9e`, 2026-10-16.
Repository: `pyrte/av1an-helper`, private, default branch `main`.
Status: implemented in five cleanup commits with a hosted-CI fixture follow-up. The sections below retain the audit
and implementation plan; validation evidence is recorded at the end.

Subsequent change: `av1an_helper2.py` was removed at the owner's request.
`av1an_helper.py` is the sole launcher. References to two launchers below describe
the historical cleanup checkpoint, not the current distribution.

## Objective

Make the repository easy to install, navigate, test, and maintain while preserving
the existing commands, encoding behavior, and saved-workdir compatibility. Keep
the current `av1an_helper_core/` package location and standard-library-only runtime.

Deliver the cleanup in five reviewable commits on `codex/repository-cleanup`.
Use ordinary forward commits so existing encoding-server checkouts can continue
updating with `git pull --ff-only`.

## Findings

| Finding | Evidence | Cleanup |
| --- | --- | --- |
| Obsolete duplicate source | Root `media.py` is unused by the launchers, package, and tests; it contains package-relative imports and predates current fixes. | Delete after confirming references again. Keep `av1an_helper_core/media.py`. |
| Stray file | `av1an_helper_core/lol` contains only a newline. | Delete. |
| Stale distribution in source control | `av1an_helper.zip` contains October 8 code and lacks later fixes and the audio-selection module. | Remove the tracked ZIP; build downloads from tags. |
| Confusing launcher examples | `av1an_helper.py` and `av1an_helper2.py` are identical compatibility launchers, but documentation alternates between them. | Use `av1an_helper.py` in examples and retain both launchers. |
| Overloaded README | 391 lines / about 43 KB, mixing installation, reference material, troubleshooting, and implementation notes. | Keep a short quick start and move detailed guidance into focused documents. |
| Broken links | README links to missing `GRAIN_SYNTHESIS_PLAN.md`; refactoring notes contain machine-specific absolute paths. | Link to maintained grain documentation and use repository-relative links. |
| Historical plans look current | Three completed feature plans sit in the root. | Move them into a clearly labeled archive. |
| Validation information has drifted | README says 172 cases / 112 units; current discovery finds 182 cases: 120 units and 62 integrations. `test-results.json` describes an October 9 run. | Archive the historical report and generate future reports from actual runs. |
| Tests dominate the root | Four test modules live beside the launchers; `test_av1an_helper.py` is 1,797 lines. | Move tests into unit/integration directories and extract shared fixtures. |
| Automation is absent | No tracked `.github/` directory; GitHub reports zero Actions workflows and no releases were listed. | Add automated checks and a reproducible release process. |
| Repository metadata is unfinished | GitHub description has spelling errors; no license is configured. | Improve description. Leave license selection to the owner. |

The local `.git` directory uses approximately 1.7 GB, but objects reachable from
`origin` total about 562 KB and GitHub reports 350 KB of repository storage.
Local storage includes two large pack files and an unfinished temporary pack.
Treat this as separate local maintenance; it does not justify rewriting GitHub
history. Ignored `dist/` and Python caches are local files, not GitHub clutter.

## Proposed layout

```text
av1an_helper.py
av1an_helper2.py                 # compatibility launcher
av1an_helper_core/               # existing runtime package
README.md
CHANGELOG.md
CONTRIBUTING.md
.gitignore
.github/
  workflows/
    checks.yml
    integration.yml
    release.yml
docs/
  README.md                     # documentation index
  usage.md                      # commands, options, batches, audio selection
  audio.md                      # layouts, preservation, preflight
  vmaf.md
  film-grain.md
  recovery.md                   # saved workdirs, resume, recover, legacy syntax
  troubleshooting.md
  architecture.md               # current module responsibilities
  repository-cleanup-plan.md
  archive/
    README.md                   # historical documents, not current instructions
    plans/
      aspect-ratio.md
      refactor.md
      vmaf.md
    validation/
      2026-10-09.json
tests/
  __init__.py
  support/                      # fixtures and helpers, no collected test cases
  unit/
  integration/
tools/
  test.py
  build-release.py
```

Exact test filenames can follow their owning modules. Keep runtime modules in
place; switching to a `src/` layout, renaming the package, or adding installation
requirements would expand this cleanup into a separate migration.

## Commit 1: Remove obsolete files and archive completed work

1. Capture the collected test identifiers and counts before moving anything.
2. Remove root `media.py`, `av1an_helper_core/lol`, and `av1an_helper.zip`.
3. Move the three completed plans and the historical validation report into
   `docs/archive/`; label their scope and dates explicitly.
4. Repair affected links immediately, including relative paths inside moved
   documents. Replace obsolete function/line references with accurate module
   references or mark them as historical.
5. Keep both launchers and the runtime package at their existing paths.
6. Extend ignore rules for release output and generated test reports without
   broadly ignoring legitimate source fixtures or all ZIP files.

Acceptance: both launchers show help from a different working directory; all 120
units pass; no runtime imports depend on deleted files; archive links resolve.

## Commit 2: Separate installation from reference documentation

1. Rewrite README around purpose, external prerequisites, clone/update commands,
   one file example, one batch example, and a documentation index. Aim for roughly
   100–150 readable lines rather than a rigid word limit.
2. Move detailed existing explanations into the documents shown above. Preserve
   audio selection, packet/layout checks, VMAF timing guarantees, SAR handling,
   grain limitations, and safe publication/recovery guidance.
3. Consolidate overlapping audio verification sections and resume/recovery
   examples. Use `av1an_helper.py` consistently; describe the other launcher once.
4. Replace the missing grain-plan link with maintained `docs/film-grain.md`.
5. Add CONTRIBUTING instructions for changes, tests, tool versions, and bug
   reports. Add a changelog starting with a clearly labeled unreleased section;
   derive any historical entries from actual commits.
6. Remove hardcoded claims about current test counts and local-only filesystem
   links from maintained documentation. Keep historical counts in the archive.

Acceptance: a new user can install/update and find an encode command from README;
every old topic remains discoverable; local Markdown links resolve; examples
match the current CLI; neither launcher nor option compatibility changes.

## Commit 3: Organize tests and provide one test entry point

1. Move unit and integration cases into separate directories. Split the large
   helper suite by responsibility: media/audio, planning/batches, retained state
   and storage, grain, and encoding workflows.
2. Extract shared synthetic-media setup and configuration helpers into
   `tests/support/` without inheriting collected test methods accidentally.
3. Update launcher paths based on the repository root. Retain tests that run
   launchers from another working directory and use Unicode/space-containing
   paths.
4. Provide `python3 tools/test.py` for units, `--integration` for integrations,
   and `--all` for both. Keep ordinary unittest discovery working within each
   directory. Retire the four inconsistent per-script integration entry points
   and update their documented replacements.
5. Add a standard-library JSON report with commit, command, tool versions,
   executed counts, skips, failures, and duration. Write it to ignored output,
   not a hand-maintained "latest results" file in the root.
6. Preserve all 182 existing cases and their assertions during relocation. Do
   not count repeated runs as additional unique cases. Add tests only for new
   runner/release behavior that needs verification.

Acceptance: the pre/post collection inventory maps one-to-one; 120 existing units
and 62 existing integrations remain available; the full integration run passes
on a provisioned host. Missing tools are explicit, and a requested CI integration
run fails rather than succeeding with an entirely skipped suite.

## Commit 4: Add GitHub checks and contribution hygiene

1. Run units, Python syntax checks, and local documentation-link checks on pull
   requests and pushes. Test Linux and macOS with the documented minimum Python
   and a maintained newer Python. Select supported runner/action versions at
   implementation time and pin third-party actions to reviewed revisions.
2. Add a separate integration workflow with a reproducible, version-recorded
   environment for av1an, FFmpeg/ffprobe with libvmaf, SVT-AV1, aomenc, and
   mkvmerge. Start with manual runs and relevant pushes; require a successful
   full run before the cleanup is merged or a release is published.
3. Upload generated reports and failure diagnostics as Actions artifacts. Show
   actual executed/skipped counts in job summaries.
4. Add concise bug and PR templates requesting the command, versions, relevant
   logs, and validation. Update the repository description to
   "AV1 encoding, audio preservation, and VMAF workflows built around av1an."
5. Use required checks on `main` if the account supports them. The ruleset API
   currently returns HTTP 403 for this private repository with a plan-upgrade
   message, so do not promise enforcement or change visibility as a workaround.

Acceptance: checks run on the cleanup branch; units require no media executables;
integration checks execute real cases; workflow permissions are limited to their
jobs; a release does not depend on a stale checked-in report.

## Commit 5: Replace uploaded ZIPs with reproducible releases

1. Build a versioned ZIP from an exact Git tag using an explicit inclusion list:
   both launchers, the entire runtime package, README, and maintained user docs.
   Include a license only after the owner has selected one.
2. Exclude caches, local output, temporary media, historical plans, test output,
   and obsolete source copies. Make archive ordering/timestamps deterministic.
3. Extract the archive into a temporary path and smoke-test both launchers from
   another working directory. Verify required modules, especially
   `audio_selection.py`, are included.
4. Publish the archive and SHA-256 checksum as assets on a tagged GitHub Release
   after successful tests. Keep `dist/` ignored; generated ZIPs stay out of Git.
5. Document Git-based updates as the normal server workflow and release assets
   as the download alternative. Choose the initial release version explicitly
   when preparing that release.

Acceptance: a clean checkout builds the same archive twice with the same hash;
extracted launchers work; release assets match their tag; the repository contains
one maintained implementation of each runtime module.

## Final validation and boundaries

Before merging, run the complete suite on the provisioned integration host,
including delayed E-AC-3 preflight, both encoders, audio copy/Opus, track selection,
batch reruns, MKV/MP4/WebM, subtitles/attachments, SAR, grain, VMAF, resume, and
recovery. Confirm no media algorithms, public flags, defaults, or saved-state
formats changed. Exercise installation from a fresh clone and the built archive.

Leave these as separate work: package installation/PyPI, a CLI rename, new
features, license choice, repository visibility, and history rewriting. For
local disk cleanup, first preserve the local-only branch and any untracked work
and verify a fresh clone. Investigate the large packs separately; do not delete
pack files by hand as part of this repository cleanup.

## Implementation checkpoint

The cleanup preserves all 182 original test methods without changing their ASTs.
Seven additional cases validate runner failure handling and tagged release
construction. Local validation passed 127 units and all 62 real media integrations
with no skips. The original launchers and runtime Python modules are unchanged
from the audit baseline; only the stray non-Python package file was removed.

CI workflows validate units on Linux/macOS and Python 3.10/3.14, with full media
coverage on macOS. The Homebrew runtime, media formula recipes, and action revisions
are pinned; the hosted OS remains runner-managed. Tagged release tooling
is installed without selecting or publishing an initial version. GitHub required
rules remain subject to the repository’s account plan. Local large Git packs,
repository visibility, and license selection remain outside this cleanup.

Hosted CI exposed unit fixtures that implicitly relied on an installed ffprobe;
the shared synthetic fixture now supplies executable discovery without changing
any original test method. Provisioning explicitly replaces runner-provided local
formula edits with the pinned recipes, only on its guarded ephemeral CI host.
