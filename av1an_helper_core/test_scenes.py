"""Make source-quality video test clips using FFmpeg and ffprobe only."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from dataclasses import asdict, dataclass, field
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile

EPSILON = 0.000001
SCORE_WIDTH, SCORE_HEIGHT = 160, 90
DEFAULT_COUNT = 5
DEFAULT_DURATION = 30.0


class SceneError(RuntimeError):
    """Invalid clip plan, unavailable tool or failed media operation."""


@dataclass(frozen=True)
class Source:
    path: Path
    video: dict
    audio: tuple[dict, ...]
    origin: float
    duration: float
    frame_rate: float


@dataclass(frozen=True)
class Scores:
    luma: float
    motion: float
    detail: float


@dataclass(frozen=True)
class Scene:
    requested: float
    start: float
    reason: str
    scores: Scores | None = field(default=None)


def finite(value: object, default: float | None = None) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError, OverflowError):
        return default


def parse_time(text: str) -> float:
    """Accept seconds, MM:SS[.sss] or HH:MM:SS[.sss]."""
    parts = text.strip().split(":")
    if not 1 <= len(parts) <= 3 or any(not re.fullmatch(r"\d+", p) for p in parts[:-1]):
        raise argparse.ArgumentTypeError(f"Invalid timestamp: {text!r}")
    if not re.fullmatch(r"\d+(?:\.\d+)?", parts[-1]):
        raise argparse.ArgumentTypeError(f"Invalid timestamp: {text!r}")
    value = finite(parts[-1])
    if value is None or (len(parts) > 1 and value >= 60):
        raise argparse.ArgumentTypeError(f"Invalid timestamp: {text!r}")
    if len(parts) == 3 and int(parts[1]) >= 60:
        raise argparse.ArgumentTypeError(f"Invalid timestamp: {text!r}")
    for i, part in enumerate(reversed(parts[:-1]), 1):
        value += int(part) * 60**i
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError(f"Invalid timestamp: {text!r}")
    return value


def positive_count(text: str) -> int:
    try:
        number = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected a whole number") from exc
    if not 1 <= number <= 100:
        raise argparse.ArgumentTypeError("Expected a count from 1 to 100")
    return number


def positive_duration(text: str) -> float:
    number = parse_time(text)
    if number <= 0:
        raise argparse.ArgumentTypeError("Duration must be greater than zero")
    return number


def fmt_seconds(seconds: float) -> str:
    return f"{seconds:.6f}"


def timestamp(seconds: float) -> str:
    ms = round(seconds * 1000)
    hours, ms = divmod(ms, 3_600_000)
    minutes, ms = divmod(ms, 60_000)
    sec, ms = divmod(ms, 1000)
    return f"{hours:02d}:{minutes:02d}:{sec:02d}.{ms:03d}"


def scene_name(prefix: str, number: int, start: float) -> str:
    return f"{prefix}_{number:03d}_{timestamp(start).replace(':', '-').replace('.', '-')}.mkv"


def run(command: list[str], timeout: int = 600) -> bytes:
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SceneError(f"Cannot run {Path(command[0]).name}: {exc}") from exc
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()[-3000:]
        raise SceneError(f"{Path(command[0]).name} failed (exit {result.returncode}):\n{detail}")
    return result.stdout


def probe_json(ffprobe: str, path: Path, *options: str, timeout: int = 120) -> dict:
    raw = run([ffprobe, "-v", "error", *options, "-of", "json", str(path)], timeout=timeout)
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SceneError(f"Invalid ffprobe response for {path}") from exc
    if not isinstance(data, dict):
        raise SceneError(f"Invalid ffprobe response for {path}")
    return data


def read_source(path: Path, ffprobe: str) -> Source:
    data = probe_json(ffprobe, path, "-show_streams", "-show_format")
    streams = data.get("streams", [])
    videos = [s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")]
    if len(videos) != 1:
        raise SceneError("Expected exactly one non-cover-art video stream; remux the desired source video first.")
    video = videos[0]
    container = data.get("format", {})
    origin = finite(container.get("start_time"), finite(video.get("start_time"), 0.0))
    assert origin is not None
    video_start = finite(video.get("start_time"), origin)
    assert video_start is not None
    video_duration = finite(video.get("duration"))
    if video_duration is None:
        try:
            video_duration = parse_time(video.get("tags", {}).get("DURATION", ""))
        except (argparse.ArgumentTypeError, AttributeError, TypeError):
            pass
    container_duration = finite(container.get("duration"))
    ends = [v for v in (container_duration,
                       None if video_duration is None else video_duration + video_start - origin)
            if v is not None and v > 0]
    if not ends:
        raise SceneError("Cannot determine source video duration.")
    try:
        fps = float(Fraction(video.get("avg_frame_rate", "0/1")))
    except (ValueError, TypeError, ZeroDivisionError):
        fps = 0.0
    if not math.isfinite(fps) or fps <= 0:
        fps = 0.0
    return Source(path=path, video=video, audio=tuple(s for s in streams if s.get("codec_type") == "audio"),
                  origin=origin, duration=min(ends), frame_rate=fps)


def read_keyframes(source: Source, ffprobe: str) -> list[float]:
    """Read container key-packet PTS without decoding the full movie."""
    print("Scanning source packet timestamps for keyframes (no video decoding)...", flush=True)
    data = probe_json(ffprobe, source.path, "-select_streams", str(source.video["index"]),
                      "-show_packets", "-show_entries", "packet=pts_time,flags", timeout=7200)
    points = set()
    for pkt in data.get("packets", []):
        if "K" not in pkt.get("flags", ""):
            continue
        pts = finite(pkt.get("pts_time"))
        if pts is not None and pts >= source.origin - EPSILON:
            points.add(max(0.0, pts - source.origin))
    if not points:
        raise SceneError("No timestamped keyframes found. Use --exact for SDR or remux the input.")
    return sorted(points)


def snap_start(requested: float, keyframes: list[float] | None, latest: float) -> float:
    if keyframes is None:
        return requested
    index = bisect_right(keyframes, requested + EPSILON) - 1
    # A delayed video track may not have a keyframe exactly at the file start.
    chosen = keyframes[max(index, 0)]
    if chosen > latest + EPSILON:
        raise SceneError("No usable keyframe before the latest possible clip start.")
    return chosen


def overlap(a: float, b: float, length: float) -> bool:
    return abs(a - b) + EPSILON < length


def nonoverlap_starts(candidates: list[float], taken: list[float], length: float) -> list[float]:
    """Earliest-finish scheduling maximizes the number of equal-length nonoverlapping clips."""
    available = []
    for start in sorted(set(candidates)):
        if any(overlap(start, other, length) for other in taken):
            continue
        if not available or not overlap(start, available[-1], length):
            available.append(start)
    return available


def evenly_spaced(latest: float, count: int) -> list[float]:
    if count == 1:
        return [latest / 2]
    return [latest * index / (count - 1) for index in range(count)]


def exact_anchors(latest: float, length: float, taken: list[float], needed: int) -> list[float]:
    # Fill available gaps without building a candidate for every frame.
    anchors = []
    start = 0.0
    while start <= latest + EPSILON and len(anchors) < needed:
        conflicts = [v + length for v in taken if overlap(start, v, length)]
        if conflicts:
            start = max(conflicts)
        else:
            anchors.append(start)
            start += length
    return anchors


def make_candidates(latest: float, length: float, count: int, pool_size: int,
                    keyframes: list[float] | None, taken: list[float]) -> list[float]:
    pool = set()
    for requested in evenly_spaced(latest, pool_size):
        try:
            actual = snap_start(requested, keyframes, latest)
        except SceneError:
            continue
        if not any(overlap(actual, other, length) for other in taken):
            pool.add(actual)
    if len(nonoverlap_starts(list(pool), taken, length)) < count:
        # If the coarse grid misses viable gaps, add feasible anchors.
        anchors = (exact_anchors(latest, length, taken, count) if keyframes is None
                   else nonoverlap_starts([k for k in keyframes if k <= latest + EPSILON], taken, length))
        if len(anchors) < count:
            raise SceneError(f"Cannot fit {count} additional non-overlapping clips. Reduce --auto or --duration"
                             " (or change manual times); SDR users can also try --exact.")
        picks = evenly_spaced(float(len(anchors) - 1), count)
        pool.update(anchors[round(index)] for index in picks)
    return sorted(pool)


def score_frames(data: bytes) -> Scores:
    frame_size = SCORE_WIDTH * SCORE_HEIGHT
    if len(data) < frame_size or len(data) % frame_size:
        raise SceneError("Automatic content analysis returned incomplete frames.")
    # Analyze the central 80% x 60% to reduce the impact of black bars.
    x0, x1 = 16, 144
    y0, y1 = 18, 72
    luma_sum = motion_sum = detail_sum = 0
    previous = None
    count = len(data) // frame_size
    width, height = x1 - x0, y1 - y0
    pixels = width * height
    for offset in range(0, len(data), frame_size):
        frame = data[offset:offset + frame_size]
        region = b"".join(frame[y*SCORE_WIDTH + x0:y*SCORE_WIDTH + x1] for y in range(y0, y1))
        luma_sum += sum(region)
        if previous is not None:
            motion_sum += sum(abs(a-b) for a,b in zip(region, previous))
        previous = region
        for y in range(height):
            row = region[y*width:(y+1)*width]
            detail_sum += sum(abs(a-b) for a,b in zip(row, row[1:]))
        detail_sum += sum(abs(a-b) for a,b in zip(region, region[width:]))
    edges = height * (width-1) + (height-1) * width
    return Scores(luma_sum / (count*pixels),
                  motion_sum / (max(1, count-1)*pixels),
                  detail_sum / (count*edges))


def analyze_candidate(source: Source, start: float, length: float, ffmpeg: str) -> Scores:
    # At most four seconds, two low-resolution gray frames per second.
    sample_duration = min(4.0, length)
    sample_start = start + (length - sample_duration) / 2
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
               "-ss", fmt_seconds(sample_start), "-i", str(source.path), "-t", fmt_seconds(sample_duration),
               "-map", f"0:{source.video['index']}", "-an", "-sn", "-dn", "-filter_threads", "1",
               "-vf", f"fps=2,scale={SCORE_WIDTH}:{SCORE_HEIGHT}:flags=fast_bilinear,format=gray",
               "-threads", "1", "-c:v", "rawvideo", "-f", "rawvideo", "-"]
    return score_frames(run(command, timeout=180))


def choose_auto(candidates: list[float], count: int, length: float, latest: float,
                scores: dict[float, Scores] | None) -> list[Scene]:
    categories = ("dark", "bright", "motion", "detail", "balanced")
    pool = sorted(candidates)
    selected = []
    median = None
    if scores:
        median = Scores(*(statistics.median(getattr(v, prop) for v in scores.values())
                          for prop in ("luma", "motion", "detail")))
    for index in range(count):
        target = latest * (index + 0.5) / count
        label = ("balanced" if count == 1 else categories[index % len(categories)]) if scores else "even"

        def order(start: float) -> tuple[float, float, float]:
            proximity = abs(start - target)
            if not scores:
                return proximity, 0.0, start
            score = scores[start]
            assert median is not None
            value = {"dark": score.luma, "bright": -score.luma, "motion": -score.motion,
                     "detail": -score.detail, "balanced": abs(score.luma-median.luma)
                     + abs(score.motion-median.motion) + abs(score.detail-median.detail)}[label]
            return value, proximity, start

        for start in sorted(pool, key=order):
            remaining = [other for other in pool if not overlap(start, other, length)]
            if len(nonoverlap_starts(remaining, [], length)) >= count - index - 1:
                selected.append(Scene(start, start, label, scores[start] if scores else None))
                pool = remaining
                break
        else:
            raise SceneError("Could not select the requested number of distinct automatic clips.")
    return selected


def plan_scenes(source: Source, manual: list[float], auto_count: int, length: float,
                keyframes: list[float] | None, strategy: str, candidates: int, ffmpeg: str) -> list[Scene]:
    latest = source.duration - length
    if latest < -EPSILON:
        raise SceneError(f"Source is only {source.duration:.3f}s long, shorter than a {length:g}s clip.")
    latest = max(0.0, latest)
    scenes = []
    taken = []
    for start in manual:
        if start > latest + EPSILON:
            raise SceneError(f"Manual start {timestamp(start)} leaves less than {length:g}s of video.")
        actual = snap_start(start, keyframes, latest)
        if any(abs(actual - existing) < EPSILON for existing in taken):
            raise SceneError(f"Manual starts resolve to the same keyframe at {timestamp(actual)}; choose distinct times.")
        scenes.append(Scene(start, actual, "manual"))
        taken.append(actual)
    if auto_count:
        pool = make_candidates(latest, length, auto_count, candidates, keyframes, taken)
        scores = None
        if strategy == "varied":
            print(f"Analyzing {len(pool)} short candidate samples for picture brightness, motion and detail...", flush=True)
            scores = {}
            for index, start in enumerate(pool, 1):
                scores[start] = analyze_candidate(source, start, length, ffmpeg)
                print(f"  Candidate {index}/{len(pool)}: {timestamp(start)}", flush=True)
        scenes.extend(choose_auto(pool, auto_count, length, latest, scores))
    return sorted(scenes, key=lambda scene: scene.start)


def is_hdr(source: Source) -> bool:
    video = source.video
    if video.get("color_transfer") in {"smpte2084", "arib-std-b67"} or video.get("color_primaries") == "bt2020":
        return True
    return any(any(word in str(s.get("side_data_type", "")).lower()
                   for word in ("dovi", "dolby vision", "mastering display", "content light", "hdr"))
               for s in video.get("side_data_list", []))


def clip_command(source: Source, scene: Scene, length: float, target: Path, ffmpeg: str,
                 exact: bool, audio: str) -> list[str]:
    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-ss", fmt_seconds(scene.start),
               "-i", str(source.path), "-t", fmt_seconds(length), "-map", f"0:{source.video['index']}"]
    if audio == "copy":
        command += ["-map", "0:a?"]
    else:
        command += ["-an"]
    if exact:
        # Force the original pixel format instead of silently converting.
        command += ["-c:v", "ffv1", "-level", "3", "-g", "1", "-pix_fmt",
                    "+" + source.video["pix_fmt"], "-fps_mode", "passthrough"]
    else:
        command += ["-c", "copy"]
    return command + ["-sn", "-dn", "-map_chapters", "-1", "-map_metadata", "0",
                      "-avoid_negative_ts", "make_zero", "-n", str(target)]


def copy_clip(source: Source, scene: Scene, length: float, output: Path,
              keyframes: list[float], ffmpeg: str, ffprobe: str, audio: str) -> None:
    """Verify the source PTS of the first copied packet before normalizing timestamps."""
    position = bisect_right(keyframes, scene.start + EPSILON)
    next_key = keyframes[position] if position < len(keyframes) else source.duration
    gap = max(0.0, next_key - scene.start)
    # A seek exactly to the target PTS can land on the preceding GOP if
    # FFmpeg's container seek index uses decode timestamps. Try inside the GOP.
    offsets = list(dict.fromkeys((min(0.3, gap / 3), 0.0, gap / 2, gap * 0.9)))
    # FFmpeg stops stream copy on decode timestamps. A small adjustment
    # for reordered frames keeps the resulting presentation duration closer
    # to the target; the actual duration is independently checked afterward.
    reorder = finite(source.video.get("has_b_frames"), 0.0) or 0.0
    end_adjustment = min(length / 4, max(0.0, reorder) / source.frame_rate) if source.frame_rate else 0.0
    original = output.with_name(".source-timestamps.mkv")
    try:
        for offset in offsets:
            original.unlink(missing_ok=True)
            command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                       "-ss", fmt_seconds(scene.start + offset), "-copyts", "-i", str(source.path),
                       "-to", fmt_seconds(source.origin + scene.start + length - end_adjustment),
                       "-map", f"0:{source.video['index']}"]
            command += ["-map", "0:a?"] if audio == "copy" else ["-an"]
            command += ["-c", "copy", "-sn", "-dn", "-map_chapters", "-1",
                        "-avoid_negative_ts", "disabled", "-n", str(original)]
            run(command, timeout=7200)
            packets = probe_json(ffprobe, original, "-select_streams", "v:0",
                                 "-read_intervals", "%+#1", "-show_packets",
                                 "-show_entries", "packet=pts_time,flags").get("packets", [])
            if not packets:
                continue
            first = finite(packets[0].get("pts_time"))
            # Matroska normally rounds timestamps to milliseconds.
            if first is not None and abs(first - (source.origin + scene.start)) <= 0.002 and "K" in packets[0].get("flags", ""):
                break
        else:
            raise SceneError(f"Cannot seek reliably to source keyframe {timestamp(scene.start)}; "
                             "try a different start or --exact (SDR only).")
        command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                   "-i", str(original), "-map", "0:v:0"]
        command += ["-map", "0:a?"] if audio == "copy" else ["-an"]
        command += ["-c", "copy", "-sn", "-dn", "-map_chapters", "-1",
                    "-avoid_negative_ts", "make_zero", "-n", str(output)]
        run(command, timeout=7200)
    finally:
        original.unlink(missing_ok=True)


def validate_clip(source: Source, clip: Path, length: float, ffprobe: str,
                  exact: bool, audio: str) -> float:
    data = probe_json(ffprobe, clip, "-show_streams", "-show_format")
    video = [s for s in data.get("streams", []) if s.get("codec_type") == "video"
             and not s.get("disposition", {}).get("attached_pic")]
    if len(video) != 1:
        raise SceneError(f"{clip.name}: expected exactly one video stream.")
    output = video[0]
    expected_codec = "ffv1" if exact else source.video.get("codec_name")
    if output.get("codec_name") != expected_codec:
        raise SceneError(f"{clip.name}: video codec changed unexpectedly.")
    for key in ("width", "height", "pix_fmt", "color_range", "color_space",
                "color_transfer", "color_primaries"):
        before = source.video.get(key)
        if before not in (None, "unknown", "unspecified", "reserved") and output.get(key) != before:
            raise SceneError(f"{clip.name}: video {key} changed ({before} -> {output.get(key)}).")
    before_dovi = next((s for s in source.video.get("side_data_list", [])
                        if "dovi configuration record" in s.get("side_data_type", "").lower()), None)
    if before_dovi:
        after_dovi = next((s for s in output.get("side_data_list", [])
                           if "dovi configuration record" in s.get("side_data_type", "").lower()), None)
        keys = ("dv_profile", "dv_level", "rpu_present_flag", "el_present_flag", "bl_present_flag",
                "dv_bl_signal_compatibility_id")
        if not after_dovi or any(before_dovi.get(k) != after_dovi.get(k) for k in keys):
            raise SceneError(f"{clip.name}: Dolby Vision configuration was not preserved by the muxer.")
    after_audio = [s.get("codec_name") for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    expected_audio = [s.get("codec_name") for s in source.audio] if audio == "copy" else []
    if after_audio != expected_audio:
        raise SceneError(f"{clip.name}: audio stream codecs/count changed unexpectedly.")
    actual = finite(data.get("format", {}).get("duration"))
    # Stream-copy packet order and B-frames can affect the final container
    # timestamp. Reject substantive deviations instead of labeling them 30s.
    tolerance = max(0.5, 6 / source.frame_rate) if source.frame_rate else 0.5
    if actual is None or abs(actual - length) > tolerance + EPSILON:
        raise SceneError(f"{clip.name}: duration {actual}s differs from requested {length:g}s "
                         f"by more than {tolerance:.3f}s. Try another start or --exact (SDR only).")
    packets = probe_json(ffprobe, clip, "-select_streams", str(output["index"]),
                         "-read_intervals", "%+#1", "-show_packets", "-show_entries", "packet=flags")
    if not packets.get("packets") or "K" not in packets["packets"][0].get("flags", ""):
        raise SceneError(f"{clip.name}: first video packet is not a marked keyframe.")
    return actual


def validate_targets(source: Path, folder: Path, names: list[str], overwrite: bool) -> None:
    if folder.exists() and not folder.is_dir():
        raise SceneError(f"Output folder is not a directory: {folder}")
    for name in [*names, "scenes.json"]:
        path = folder / name
        if path.resolve() == source.resolve() or (path.exists() and os.path.samefile(path, source)):
            raise SceneError(f"Output would overwrite the source: {path}")
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise SceneError(f"Refusing non-regular output path: {path}")
        if path.exists() and not overwrite:
            raise SceneError(f"Output already exists: {path}; use --overwrite or another output folder.")


def publish(staged: Path, final: Path, overwrite: bool) -> None:
    if overwrite:
        os.replace(staged, final)
    else:
        # No clobber even if another process created it after validation.
        os.link(staged, final)
        staged.unlink()


def add_arguments(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """Register the same options on the main CLI and the standalone entry point."""
    p.description = __doc__
    p.epilog = ("Manual times are starts (MM:SS, HH:MM:SS or seconds). If neither --times nor --auto "
                "is given, five automatically spaced clips are selected.")
    p.add_argument("source", type=Path, help="source video")
    p.add_argument("-o", "--output-dir", type=Path, help="default: SOURCE_STEM-test-scenes beside input")
    p.add_argument("--times", "--time", type=parse_time, nargs="+", action="extend", default=[],
                   metavar="TIME", help="one or more manual start times; may repeat or combine with --auto")
    p.add_argument("--auto", nargs="?", const=DEFAULT_COUNT, type=positive_count, metavar="N",
                   help="select N additional non-overlapping automatic clips (default 5)")
    p.add_argument("--strategy", choices=("even", "varied"), default="even",
                   help="even spacing (fast) or brightness/motion/detail analysis for automatic clips")
    p.add_argument("--candidates", type=positive_count, metavar="N",
                   help="candidate grid for automatic selection (default: max(12, 4*N), capped at 100)")
    p.add_argument("--duration", type=positive_duration, default=DEFAULT_DURATION, metavar="SECONDS",
                   help="clip duration (default 30 seconds)")
    p.add_argument("--prefix", default="scene", help="safe filename prefix (default scene)")
    p.add_argument("--audio", choices=("none", "copy"), default="none",
                   help="drop audio for video testing (default) or retain all original tracks")
    p.add_argument("--exact", action="store_true",
                   help="start at requested time with lossless FFV1 video; SDR/video-only, not HDR/DV")
    p.add_argument("--dry-run", action="store_true", help="show selected timestamps without creating files")
    p.add_argument("--overwrite", action="store_true", help="replace matching outputs only; never delete other clips")
    return p


def parser() -> argparse.ArgumentParser:
    return add_arguments(argparse.ArgumentParser())


def main(argv: list[str] | None = None) -> int:
    return run_args(parser().parse_args(argv))


def run_args(args: argparse.Namespace) -> int:
    """Execute an already-parsed scene extraction request."""
    try:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", args.prefix):
            raise SceneError("--prefix may contain only ASCII letters, numbers, hyphens and underscores.")
        if args.exact and args.audio != "none":
            raise SceneError("--exact is video-only; use --audio none or the default stream-copy mode.")
        auto_count = args.auto if args.auto is not None else (0 if args.times else DEFAULT_COUNT)
        if auto_count and args.strategy == "varied" and args.duration < 0.5:
            raise SceneError("Varied selection requires a clip duration of at least 0.5 seconds.")
        if args.candidates is not None and args.candidates < auto_count:
            raise SceneError("--candidates must be at least --auto.")
        pool_size = args.candidates or min(100, max(12, auto_count * 4))
        source_path = args.source.expanduser().resolve()
        if not source_path.is_file():
            raise SceneError(f"Source is not a file: {source_path}")
        ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
        if not ffmpeg or not ffprobe:
            raise SceneError("Both ffmpeg and ffprobe must be installed on PATH.")
        source = read_source(source_path, ffprobe)
        if args.exact and (is_hdr(source) or not source.video.get("pix_fmt")):
            raise SceneError("--exact cannot safely preserve HDR/dynamic metadata or unknown pixel formats; use stream copy.")
        folder = (args.output_dir or source.path.with_name(source.path.stem + "-test-scenes")).expanduser().resolve()
        if folder.exists() and not folder.is_dir():
            raise SceneError(f"Output folder is not a directory: {folder}")
        if not args.dry_run and (folder / "scenes.json").exists() and not args.overwrite:
            raise SceneError(f"{folder / 'scenes.json'} exists; choose another folder or use --overwrite.")
        keyframes = None if args.exact else read_keyframes(source, ffprobe)
        scenes = plan_scenes(source, args.times, auto_count, args.duration, keyframes,
                             args.strategy, pool_size, ffmpeg)
        names = [scene_name(args.prefix, n, scene.start) for n, scene in enumerate(scenes, 1)]
        print(f"Source: {source.path}\nDuration: {timestamp(source.duration)}\nOutput folder: {folder}")
        print(f"Mode: {'lossless FFV1 (exact seek)' if args.exact else 'original codec (keyframe-aligned stream copy)'};"
              f" target {args.duration:g}s; audio {args.audio}")
        for name, scene in zip(names, scenes):
            suffix = ""
            if abs(scene.requested-scene.start) > EPSILON:
                suffix = f", requested {timestamp(scene.requested)}"
            print(f"  {name}: {timestamp(scene.start)}–{timestamp(scene.start+args.duration)} "
                  f"({scene.reason}{suffix})")
        if args.dry_run:
            print("Dry run: no output files created.")
            return 0
        validate_targets(source.path, folder, names, args.overwrite)
        folder.mkdir(parents=True, exist_ok=True)
        existing_clips = sorted(p.name for p in folder.glob(f"{args.prefix}_*.mkv") if p.name not in names)
        if existing_clips:
            print(f"Warning: {len(existing_clips)} other matching clip(s) already exist in the folder; "
                  "they will be left unchanged and excluded from this run's manifest.", flush=True)
        records = []
        with tempfile.TemporaryDirectory(prefix=".test-scenes-", dir=folder) as temporary:
            stage = Path(temporary)
            for i, (name, scene) in enumerate(zip(names, scenes), 1):
                print(f"Creating and verifying {i}/{len(names)}: {name}", flush=True)
                output = stage / name
                if args.exact:
                    run(clip_command(source, scene, args.duration, output, ffmpeg, True, args.audio), timeout=7200)
                else:
                    assert keyframes is not None
                    copy_clip(source, scene, args.duration, output, keyframes, ffmpeg, ffprobe, args.audio)
                actual = validate_clip(source, output, args.duration, ffprobe, args.exact, args.audio)
                records.append({"filename": name, "requested_start_seconds": scene.requested,
                                "source_start_seconds": scene.start,
                                "nominal_end_seconds": scene.start + args.duration,
                                "target_duration_seconds": args.duration, "actual_duration_seconds": actual,
                                "selection": scene.reason, "sample_scores": asdict(scene.scores) if scene.scores else None})
            manifest = {"manifest_version": 1, "source": str(source.path), "source_size_bytes": source.path.stat().st_size,
                        "source_duration_seconds": source.duration, "source_codec": source.video.get("codec_name"),
                        "source_pixel_format": source.video.get("pix_fmt"),
                        "clip_mode": "lossless_ffv1" if args.exact else "stream_copy", "audio": args.audio,
                        "target_duration_seconds": args.duration, "strategy": args.strategy, "clips": records}
            manifest_path = stage / "scenes.json"
            manifest_path.write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            validate_targets(source.path, folder, names, args.overwrite)
            for name in [*names, "scenes.json"]:
                publish(stage / name, folder / name, args.overwrite)
        print(f"Created {len(names)} verified test scene(s) in {folder}; see scenes.json for timing and selection details.")
        return 0
    except (SceneError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
