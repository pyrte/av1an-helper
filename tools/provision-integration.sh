#!/usr/bin/env bash
# Install the media toolchain on an ephemeral GitHub-hosted macOS runner.
set -euo pipefail

if [[ "$(uname -s)" != Darwin || "${CI:-}" != true || -z "${RUNNER_TEMP:-}" ]]; then
  echo "Provisioning is restricted to ephemeral macOS CI runners. See CONTRIBUTING.md for local prerequisites." >&2
  exit 1
fi

# Freeze formula sources, dependency recipes, and bottle checksums together.
# Homebrew's own runtime and the hosted OS remain runner-managed.
toolchain_revision=2eeb0165c75166d7f5e1876149290528a36f438b
export HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_INSTALL_FROM_API=1
toolchain_core="$(brew --repository)/Library/Taps/homebrew/homebrew-core"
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
  printf '%s\n' "$(brew --prefix ffmpeg-full)/bin" "$(brew --prefix)/bin" >> "$GITHUB_PATH"
fi
mkdir -p test-output
brew info --json=v2 ffmpeg-full av1an svt-av1 aom mkvtoolnix > test-output/toolchain.json
printf '%s\n' "$toolchain_revision" > test-output/homebrew-core-revision.txt
python3 - <<'PY'
from tools.test import integration_environment
versions, errors = integration_environment()
for name, version in versions.items():
    print(name + ': ' + version.splitlines()[0])
if errors:
    raise SystemExit('\n'.join(errors))
PY
