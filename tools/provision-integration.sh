#!/usr/bin/env bash
# Install the media toolchain on an ephemeral GitHub-hosted macOS runner.
set -euo pipefail

if [[ "$(uname -s)" != Darwin || "${CI:-}" != true || -z "${RUNNER_TEMP:-}" ]]; then
  echo "Provisioning is restricted to ephemeral macOS CI runners. See CONTRIBUTING.md for local prerequisites." >&2
  exit 1
fi

# Freeze the package-manager runtime, recipes, and bottle checksums together.
# The hosted OS remains runner-managed.
# This revision supports the resource :test DSL used by the pinned core tree.
brew_revision=19fe946b9a257cb41ebb5cef5c592ba7923d1f3b
toolchain_revision=2eeb0165c75166d7f5e1876149290528a36f438b
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_FROM_API=1
# Do not inspect or migrate the hosted image's unrelated preinstalled formulae.
# Install the requested pinned tools/dependencies without a global cleanup pass.
export HOMEBREW_NO_INSTALLED_DEPENDENTS_CHECK=1 HOMEBREW_NO_INSTALL_CLEANUP=1
toolchain_brew="$(brew --repository)"
git -C "$toolchain_brew" fetch --depth 1 origin "$brew_revision"
git -C "$toolchain_brew" checkout --force --detach "$brew_revision"
toolchain_core="$toolchain_brew/Library/Taps/homebrew/homebrew-core"
if [[ ! -d "$toolchain_core/.git" ]]; then
  mkdir -p "$toolchain_core"
  git -C "$toolchain_core" init
  git -C "$toolchain_core" remote add origin https://github.com/Homebrew/homebrew-core.git
fi
git -C "$toolchain_core" fetch --depth 1 origin "$toolchain_revision"
# Hosted images may ship uncommitted formula patches. This runner-only checkout
# deliberately uses the pinned recipes, including their exact source checksums.
git -C "$toolchain_core" checkout --force --detach "$toolchain_revision"
brew install ffmpeg-full av1an svt-av1 aom mkvtoolnix

export PATH="$(brew --prefix ffmpeg-full)/bin:$(brew --prefix)/bin:$PATH"
if [[ -n "${GITHUB_PATH:-}" ]]; then
  # The runner gives later entries priority. Its existing PATH already contains
  # Homebrew's bin directory; add only the full FFmpeg override for later steps.
  printf '%s\n' "$(brew --prefix ffmpeg-full)/bin" >> "$GITHUB_PATH"
fi
mkdir -p test-output
brew info --json=v2 ffmpeg-full av1an svt-av1 aom mkvtoolnix > test-output/toolchain.json
printf '%s\n' "$toolchain_revision" > test-output/homebrew-core-revision.txt
printf '%s\n' "$brew_revision" > test-output/homebrew-revision.txt
python3 - <<'PY'
from tools.test import integration_environment
versions, errors = integration_environment()
for name, version in versions.items():
    print(name + ': ' + version.splitlines()[0])
if errors:
    raise SystemExit('\n'.join(errors))
PY
