"""Tools for av1an helper."""
from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Any
from .media import selected_audio
from .models import Config, EncodeError
from .processes import captured


def dependencies(config: Config, info: dict[str, Any]) -> dict[str, str]:
    if config.recover_workdir or config.vmaf_only:
        tools = {name: shutil.which(name) for name in ("ffmpeg", "ffprobe")}
        missing = [name for name, path in tools.items() if not path]
        if missing:
            raise EncodeError("Missing executables on PATH: " + ", ".join(missing))
        return {name: str(path) for name, path in tools.items()}
    required = ["av1an", "ffmpeg", "ffprobe", "SvtAv1EncApp" if config.encoder == "svt-av1" else "aomenc"]
    paths = {name: shutil.which(name) for name in required}
    missing = [name for name, path in paths.items() if not path]
    if missing:
        raise EncodeError("Missing executables on PATH: " + ", ".join(missing))
    tools = {name: str(path) for name, path in paths.items()}
    help_text = captured([tools[required[-1]], "--help"])
    if config.encoder == "svt-av1":
        needed = ["--preset", "--lp", "--crf" if config.mode == "crf" else "--tbr"]
        if config.mode == "vbr":
            needed += ["--pass", "--stats"]
        if any(flag not in help_text for flag in needed):
            raise EncodeError("Installed SVT-AV1 lacks required options; use a recent SvtAv1EncApp build")
        if config.disable_temporal_filtering:
            needed = ["--enable-tf", "--enable-kf-tf"]
            missing_flags = [flag for flag in needed if not re.search(re.escape(flag) + r"(?=\s|=|$)", help_text)]
            if missing_flags:
                raise EncodeError("Installed SVT-AV1 lacks temporal filtering controls: "
                                  + ", ".join(missing_flags) + ". Use a recent SvtAv1EncApp build")
        preset_line = next((line for line in help_text.splitlines() if "--preset" in line and "[" in line), "")
        preset_range = re.search(r"\[(-?\d+)-(\d+)\]", preset_line)
        if preset_range and config.speed > int(preset_range[2]):
            raise EncodeError(f"Installed SVT-AV1 supports presets only through {preset_range[2]}")
    if config.film_grain:
        needed = (["--film-grain", "--film-grain-denoise"] if config.encoder == "svt-av1"
                  else ["--denoise-noise-level", "--enable-dnl-denoising"])
        missing_flags = [flag for flag in needed if not re.search(re.escape(flag) + r"(?=\s|=|$)", help_text)]
        if missing_flags:
            raise EncodeError(f"Installed {config.encoder} lacks native grain options: {', '.join(missing_flags)}. "
                              "Install an encoder build with grain modeling/denoising support")
        trace_help = captured([tools["ffmpeg"], "-hide_banner", "-h", "bsf=trace_headers"])
        if not re.search(r"Supported codecs:.*\bav1\b", trace_help):
            raise EncodeError("Grain verification requires FFmpeg trace_headers support for AV1; use a compatible FFmpeg build")
        # Help includes build/version information as well as compiled controls.
        tools["grain_build"] = hashlib.sha256(help_text.encode()).hexdigest()
    if config.audio == "opus" and selected_audio(info, config):
        opus_help = captured([tools["ffmpeg"], "-hide_banner", "-h", "encoder=libopus"])
        if "libopus AVOptions" not in opus_help:
            raise EncodeError("Installed FFmpeg was built without the libopus encoder")
    if config.concat != "ffmpeg" and config.output.suffix.lower() == ".mkv":
        mkvmerge = shutil.which("mkvmerge")
        if not mkvmerge and config.concat == "mkvmerge":
            raise EncodeError("Missing executable on PATH: mkvmerge; install it or use --concat ffmpeg")
        if mkvmerge:
            # Test startup before hours of encoding. A binary on PATH can still
            # crash when the shell names a locale unavailable on this host.
            try:
                captured([mkvmerge, "--version"])
            except EncodeError as exc:
                hint = ("The locale requested by LANG/LC_* may not be installed. "
                        "Try LC_ALL=C LANG=C mkvmerge --version, then run the helper with that same environment. "
                        if "locale" in str(exc).lower() else "")
                raise EncodeError("mkvmerge startup check failed before encoding. " + hint
                                  + "Alternatively select --concat ffmpeg.\n" + str(exc)) from exc
            tools["mkvmerge"] = mkvmerge
    return tools


def cgroup_cpu_limit() -> int | None:
    """Read v1/v2 quotas, including limits inherited from mounted ancestors."""
    if not sys.platform.startswith("linux"):
        return None
    directories: set[tuple[Path, str]] = {(Path("/sys/fs/cgroup"), "v2"),
                                        (Path("/sys/fs/cgroup/cpu"), "v1"),
                                        (Path("/sys/fs/cgroup/cpu,cpuacct"), "v1")}
    try:
        groups = [line.split(":", 2) for line in Path("/proc/self/cgroup").read_text().splitlines()]
        for line in Path("/proc/self/mountinfo").read_text().splitlines():
            before, after = line.split(" - ", 1)
            fields, mount = before.split(), after.split()
            if mount[0] not in {"cgroup", "cgroup2"}:
                continue
            kind = "v2" if mount[0] == "cgroup2" else "v1"
            if kind == "v1" and "cpu" not in mount[2].split(","):
                continue
            def unescape(value: str) -> str:
                return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value)
            root, mountpoint = Path(unescape(fields[3])), Path(unescape(fields[4]))
            for _, controllers, group in groups:
                if (kind == "v2" and controllers) or (kind == "v1" and "cpu" not in controllers.split(",")):
                    continue
                group_path = Path(group)
                # A namespaced cgroup can expose '/' with the host subtree as
                # the mount root. Its quota then lives at the mountpoint.
                relative = group_path.relative_to(root) if group_path.is_relative_to(root) else Path()
                current = mountpoint / relative
                while current.is_relative_to(mountpoint):
                    directories.add((current, kind))
                    if current == mountpoint:
                        break
                    current = current.parent
    except (OSError, ValueError, IndexError):
        pass
    limits = []
    for directory, kind in directories:
        try:
            if kind == "v2":
                quota, period = (directory / "cpu.max").read_text().split()
                if quota == "max":
                    continue
            else:
                quota = (directory / "cpu.cfs_quota_us").read_text().strip()
                period = (directory / "cpu.cfs_period_us").read_text().strip()
            if int(quota) > 0 and int(period) > 0:
                limits.append(max(1, math.ceil(int(quota) / int(period))))
        except (OSError, ValueError):
            continue
    return min(limits) if limits else None


def available_cpus() -> tuple[int, str]:
    count = None
    reason = "fallback of one logical CPU"
    affinity = getattr(os, "sched_getaffinity", None)
    if affinity:
        try:
            count = len(affinity(0)) or None
            if count:
                reason = "process CPU affinity"
        except (OSError, NotImplementedError):
            pass
    if not count:
        process_count = getattr(os, "process_cpu_count", None)
        if process_count:
            count = process_count()
            if count:
                reason = "os.process_cpu_count()"
    if not count:
        count = os.cpu_count()
        if count:
            reason = "os.cpu_count()"
    count = max(1, count or 1)
    quota = cgroup_cpu_limit()
    if quota is not None:
        count = min(count, quota)
        reason += f", cgroup quota ceiling {quota} logical CPU(s)"
    return count, reason


def resolve_vmaf_threads(config: Config) -> tuple[int, str]:
    cpus, reason = available_cpus()
    if isinstance(config.vmaf_threads, int):
        return config.vmaf_threads, f"explicit override; {cpus} available ({reason})"
    if config.vmaf_threads == "max" or config.workers == 0:
        policy = "max" if config.vmaf_threads == "max" else "auto with automatic encoder workers"
        return cpus, f"{policy}; {reason}"
    return min(cpus, config.workers * config.threads), (
        f"auto: {config.workers} workers * {config.threads} threads, capped at {cpus} ({reason})")

