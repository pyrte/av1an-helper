#!/usr/bin/env python3
"""Build and smoke-test a deterministic ZIP from an existing version tag."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
from urllib.parse import quote, unquote, urlsplit
import zipfile

ROOT = Path(__file__).resolve().parents[1]
USER_DOCS = {"docs/README.md", "docs/usage.md", "docs/audio.md", "docs/vmaf.md",
             "docs/film-grain.md", "docs/hdr.md", "docs/recovery.md", "docs/troubleshooting.md", "docs/architecture.md", "docs/test-scenes.md"}
ROOT_FILES = {"av1an_helper.py", "README.md", "CHANGELOG.md", "LICENSE", "LICENSE.md", "tools/test_scenes.py"}
REQUIRED = {"av1an_helper.py", "README.md", "av1an_helper_core/__init__.py",
            "av1an_helper_core/cli.py", "av1an_helper_core/audio_selection.py"}


def git(repository: Path, *arguments: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repository), *arguments], stderr=subprocess.PIPE)


def release_links(text: str, path: str, included: set[str], tag: str) -> str:
    """Send development/archive links to the same tag rather than ship those files."""
    def replace(match):
        target = urlsplit(match[2])
        if target.scheme or target.netloc or not target.path:
            return match[0]
        parts = []
        for part in (PurePosixPath(path).parent / unquote(target.path)).parts:
            if part == "..":
                if parts:
                    parts.pop()
            elif part != ".":
                parts.append(part)
        normalized = "/".join(parts)
        if normalized in included:
            return match[0]
        url = "https://github.com/pyrte/av1an-helper/blob/" + quote(tag, safe="") + "/" + quote(normalized, safe="/")
        if target.fragment:
            url += "#" + target.fragment
        return match[1] + url + match[3]
    return re.sub(r"(\[[^\]]*\]\()([^\s)]+)(\))", replace, text)


def build_release(repository: Path, tag: str, output_dir: Path) -> tuple[Path, str]:
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?", tag):
        raise ValueError("Use an existing version tag such as v0.1.0 or v0.1.0-rc.1")
    commit = git(repository, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}").decode().strip()
    entries = {}
    for record in git(repository, "ls-tree", "-rz", commit).split(b"\0"):
        if not record:
            continue
        metadata, path_bytes = record.split(b"\t", 1)
        mode, kind, _ = metadata.decode().split()
        path = path_bytes.decode()
        parts = PurePosixPath(path).parts
        runtime = path.startswith("av1an_helper_core/") and "__pycache__" not in parts and not path.endswith((".pyc", ".DS_Store"))
        if path in ROOT_FILES or path in USER_DOCS or runtime:
            if kind != "blob" or mode not in {"100644", "100755"}:
                raise ValueError(f"Unsupported release entry: {path} ({mode} {kind})")
            entries[path] = mode
    missing = REQUIRED - entries.keys()
    if missing:
        raise ValueError("Tag is missing required runtime files: " + ", ".join(sorted(missing)))
    output_dir.mkdir(parents=True, exist_ok=True)
    name = f"av1an-helper-{tag}"
    archive = output_dir / f"{name}.zip"
    temporary = archive.with_suffix(".zip.tmp")
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
            for path, mode in sorted(entries.items()):
                data = git(repository, "show", f"{commit}:{path}")
                if path.endswith(".md"):
                    data = release_links(data.decode("utf-8"), path, set(entries), tag).encode("utf-8")
                info = zipfile.ZipInfo(f"{name}/{path}", date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = (0o100755 if mode == "100755" else 0o100644) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                bundle.writestr(info, data, compresslevel=9)
        with tempfile.TemporaryDirectory(prefix="av1an-release-") as directory:
            working = Path(directory) / "other working directory ['] ü"
            working.mkdir()
            with zipfile.ZipFile(temporary) as bundle:
                bundle.extractall(directory)
            subprocess.run([sys.executable, str(Path(directory) / name / "av1an_helper.py"), "--help"],
                           cwd=working, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, check=True, timeout=30)
            if "av1an_helper_core/test_scenes.py" in entries:
                subprocess.run([sys.executable, str(Path(directory) / name / "av1an_helper.py"), "tools", "--help"],
                               cwd=working, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, check=True, timeout=30)
            if "tools/test_scenes.py" in entries:
                subprocess.run([sys.executable, str(Path(directory) / name / "tools/test_scenes.py"), "--help"],
                               cwd=working, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, check=True, timeout=30)
        temporary.replace(archive)
    finally:
        temporary.unlink(missing_ok=True)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    archive.with_suffix(".zip.sha256").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    return archive, digest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True, help="existing vMAJOR.MINOR.PATCH tag; never reads dirty source files")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    args = parser.parse_args(argv)
    try:
        archive, digest = build_release(ROOT, args.tag, args.output_dir)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f"Release build failed: {exc}", file=sys.stderr)
        return 1
    print(f"Archive: {archive}\nSHA-256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
