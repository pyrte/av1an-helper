"""Storage for av1an helper."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
from .models import Config, EncodeError


def should_skip_encode(config: Config) -> bool:
    return config.operation == "encode" and not config.overwrite and config.output.is_file()


def recover_encoded(config: Config, work: Path) -> Path:
    retained = config.recover_workdir / ("encoded" + config.output.suffix.lower())
    staged = work / retained.name
    # Work on a new file/link so recovery never removes or overwrites retained
    # encoded video, chunk statistics, logs, or the selected source.
    try:
        os.link(retained, staged)
    except OSError:
        shutil.copy2(retained, staged)
    return staged


def publish(staged: Path, destination: Path, overwrite: bool) -> None:
    if overwrite:
        os.replace(staged, destination)
    else:
        # Same-filesystem hard link is atomic and fails if a destination appears
        # while encoding. Unlike check-then-rename, it cannot clobber that file.
        try:
            os.link(staged, destination)
        except FileExistsError as exc:
            raise EncodeError(f"Output appeared during encoding and was not overwritten: {destination}") from exc
        staged.unlink()


def paths_alias(first: Path, second: Path) -> bool:
    return (str(first.resolve()).casefold() == str(second.resolve()).casefold()
            or (first.exists() and second.exists() and os.path.samefile(first, second)))



def atomic_json(destination: Path, data) -> None:
    """Replace one JSON file only after a complete same-filesystem write."""
    import json
    import tempfile
    descriptor, temporary = tempfile.mkstemp(prefix="." + destination.name + ".", dir=destination.parent)
    staged = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as output:
            json.dump(data, output, indent=2, allow_nan=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(staged, destination)
    finally:
        staged.unlink(missing_ok=True)


def create_workdir(destination: Path, kind: str, parent: Path | None = None) -> Path:
    import tempfile
    directory = parent if parent is not None else destination.parent
    directory.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix="." + destination.stem + "." + kind + "-", dir=directory))


def cleanup_workdir(work: Path | None, success: bool, keep_temp: bool) -> None:
    """Only pass workdirs owned by this run, never retained reuse sources."""
    if work is not None and success and not keep_temp:
        shutil.rmtree(work, ignore_errors=True)
