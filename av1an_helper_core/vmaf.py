"""Vmaf for av1an helper."""
from __future__ import annotations

from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from decimal import Decimal
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import shlex
import shutil
import statistics
import tempfile
import threading
import time
from typing import Any
from .media import aspect_ratio_text, parse_aspect_ratio, probe, streams
from .models import Config, EncodeError, VmafOptions
from .preprocessing import cropped_video
from .processes import captured, stream_process
from .storage import paths_alias, publish
from .tools import available_cpus


VMAF_MODEL = "vmaf_v0.6.1"


VMAF_PIX_FORMAT = "yuv420p10le"


def vmaf_report_paths(config: Config) -> dict[str, Path]:
    log = config.vmaf_log or config.output.with_name(config.output.stem + ".vmaf.log")
    base = log.with_suffix("") if log.suffix else log
    return {"log": log, "frames": Path(str(base) + ".frames.json"),
            "summary": Path(str(base) + ".summary.json")}


def validate_vmaf_paths(config: Config, media: list[Path] | None = None) -> None:
    targets = list(vmaf_report_paths(config).values())
    protected = media or [config.input, config.output, config.reference_input or config.input]
    for index, target in enumerate(targets):
        if any(paths_alias(target, path) for path in protected + targets[:index]):
            raise EncodeError(f"VMAF report path aliases media or another report: {target}")
        if any(target.resolve().is_relative_to(path.resolve()) for path in protected):
            raise EncodeError(f"VMAF report path is inside a media file path: {target}")
        if target.is_symlink():
            raise EncodeError(f"VMAF report path must not be a symlink: {target}")
        if target.exists() and (not target.is_file() or not config.overwrite):
            raise EncodeError(f"VMAF report already exists or is not a file; use --overwrite for reports: {target}")
        for retained in (config.recover_workdir, config.resume_workdir):
            if retained and target.resolve().is_relative_to(retained):
                raise EncodeError("VMAF reports must be outside retained encoding working directories")
        parent = target.parent
        while not parent.exists():
            parent = parent.parent
        if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
            raise EncodeError(f"VMAF report parent is not a writable directory: {parent}")


def comparison_video(info: dict[str, Any], options: VmafOptions | None = None) -> dict[str, Any]:
    videos = streams(info, "video")
    if not videos or videos[0].get("disposition", {}).get("attached_pic"):
        raise EncodeError("VMAF requires a real first video stream (0:v:0); remux cover art first")
    video = videos[0]
    hdr = {"smpte2084", "arib-std-b67"}
    if not (options and options.hdr) and (video.get("color_transfer") in hdr or video.get("color_primaries") == "bt2020"
            or any(any(word in side.get("side_data_type", "").lower()
                       for word in ("mastering", "content light", "dovi", "hdr"))
                   for side in video.get("side_data_list", []))):
        raise EncodeError(f"HDR video is unsupported by the standard {VMAF_MODEL} SDR model; no tone mapping is performed")
    if options and options.hdr and (video.get("color_transfer") != "smpte2084" or video.get("color_primaries") != "bt2020" or video.get("pix_fmt") != "yuv420p10le"):
        raise EncodeError("HDR VMAF requires matching 10-bit BT.2020 PQ sources and a compatible model; no tone mapping is performed")
    if video.get("pix_fmt") not in {"yuv420p", "yuv420p10le", "yuvj420p"}:
        raise EncodeError(f"Unsupported VMAF source pixel format {video.get('pix_fmt')!r}; supported: SDR 8/10-bit YUV 4:2:0")
    if video.get("field_order", "unknown") not in {"progressive", "unknown"}:
        raise EncodeError("VMAF comparison requires progressive video; no deinterlacing is performed")
    if not video.get("width") or not video.get("height"):
        raise EncodeError("VMAF cannot determine video dimensions")
    return video


def rational(value: Any) -> float | None:
    try:
        result = float(Fraction(str(value)))
        return result if math.isfinite(result) and result > 0 else None
    except (ValueError, ZeroDivisionError):
        return None


def check_comparison(reference: dict[str, Any], distorted: dict[str, Any], options: VmafOptions | None = None) -> None:
    before, after = comparison_video(reference, options), comparison_video(distorted, options)
    before = cropped_video(before, options.crop if options else None)
    for key in ("width", "height"):
        if before[key] != after[key]:
            raise EncodeError(f"VMAF {key} mismatch: {before[key]} -> {after[key]}; no resizing is performed")
    first, second = rational(before.get("avg_frame_rate")), rational(after.get("avg_frame_rate"))
    if first and second and abs(first - second) > max(first, second) * 0.0001:
        raise EncodeError(f"VMAF frame cadence mismatch: {first:g} -> {second:g}; no FPS conversion is performed")
    unknown = {None, "unknown", "unspecified", "reserved"}
    for key in ("color_range", "color_space", "color_transfer", "color_primaries", "chroma_location"):
        a, b = before.get(key), after.get(key)
        if key == "color_range":
            a = "pc" if before.get("pix_fmt") == "yuvj420p" else a
            b = "pc" if after.get("pix_fmt") == "yuvj420p" else b
        if a not in unknown and b not in unknown and a != b:
            raise EncodeError(f"VMAF incompatible {key}: {a!r} -> {b!r}; no color normalization is performed")
    aspect_compatibility(before, after)


def aspect_compatibility(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    reference = parse_aspect_ratio(before.get("sample_aspect_ratio"), "reference SAR")
    distorted = parse_aspect_ratio(after.get("sample_aspect_ratio"), "distorted SAR")
    values = f"reference SAR {aspect_ratio_text(reference)}; distorted SAR {aspect_ratio_text(distorted)}"
    if reference is not None and distorted is not None and reference != distorted:
        raise EncodeError(f"VMAF aspect-ratio mismatch: {values}. For corresponding, unresized pictures, "
                          "repair a separate copy with a stream-copy remux using -aspect:v:0 and the reference DAR "
                          "(width/height * SAR), then re-run VMAF. Analysis never modifies media.")
    known = reference is not None and distorted is not None
    return {"status": "compatible" if known else "unknown",
            "reference_sar": aspect_ratio_text(reference), "distorted_sar": aspect_ratio_text(distorted),
            "note": ("Exact rational SAR equality established: " if known else
                     "Aspect compatibility could not be established because SAR is unknown: ") + values}


def model_filter(options: VmafOptions | None) -> str:
    if options and options.hdr and not options.model:
        raise EncodeError("HDR VMAF requires a compatible custom model")
    model = "model=path=vmaf-model.json" if options and options.model else f"model=version={VMAF_MODEL}"
    features = {"psnr": "psnr", "ssim": "float_ssim", "cambi": "cambi"}
    if options and options.features:
        model += ":feature=" + "|".join("name=" + features[name] for name in options.features)
    return model

def stage_model(options: VmafOptions | None, work: Path) -> None:
    if options and options.model:
        shutil.copyfile(options.model, work / "vmaf-model.json")

def extra_metrics(raw: dict, options: VmafOptions | None) -> dict:
    if not options or not options.features:
        return {}
    prefixes = {"psnr": "psnr", "ssim": "float_ssim", "cambi": "cambi"}
    pooled = raw.get("pooled_metrics", {})
    result = {}
    for feature in options.features:
        keys = [key for key in pooled if key.startswith(prefixes[feature])]
        if not keys:
            raise EncodeError(f"Requested libvmaf feature {feature} produced no results")
        for key in keys:
            try:
                values = [float(frame["metrics"][key]) for frame in raw["frames"]]
                mean = float(pooled[key]["mean"])
                if not all(math.isfinite(v) for v in (*values, mean)):
                    raise ValueError
            except (KeyError, TypeError, ValueError) as exc:
                raise EncodeError(f"Requested metric {key} lacks finite per-frame scores") from exc
            result[key] = {"mean": mean, "minimum": min(values), "maximum": max(values), "frame_count": len(values)}
    return result

def vmaf_command(reference: Path, distorted: Path, ffmpeg: str, threads: int, options: VmafOptions | None = None) -> list[str]:
    # run_vmaf validates every original timestamp and both frame counts first.
    # Pair those validated frames by index on a comparison-only clock. With
    # original PTS, framesync can signal secondary EOF one tick after its last
    # frame, before a slightly later (but valid) rounded primary timestamp.
    crop = "crop=" + options.crop + "," if options and options.crop else ""
    graph = (f"[0:v:0]{crop}settb=AVTB,setpts=N,format={VMAF_PIX_FORMAT}[ref];"
             f"[1:v:0]settb=AVTB,setpts=N,format={VMAF_PIX_FORMAT}[dist];"
             f"[dist][ref]libvmaf={model_filter(options)}:n_threads={threads}:"
             "n_subsample=1:log_fmt=json:log_path=vmaf.frames.json:shortest=1:repeatlast=0:ts_sync_mode=nearest[score]")
    return [ffmpeg, "-hide_banner", "-nostdin", "-nostats", "-xerror", "-i", str(reference),
            "-i", str(distorted), "-filter_complex", graph, "-map", "[score]", "-an", "-sn", "-dn",
            "-fps_mode", "passthrough", "-progress", "pipe:1", "-stats_period", "1", "-f", "null", "-"]


def vmaf_preflight(config: Config, reference: dict[str, Any], tools: dict[str, str],
                   work: Path, threads: int) -> None:
    log = work / "vmaf-preflight.log"
    log.write_text("VMAF preflight status: incomplete\n", encoding="utf-8")
    scratch = work / "vmaf-preflight"
    try:
        video = comparison_video(reference, config.analysis)
        width, height = 192, 108
        if config.analysis and "cambi" in config.analysis.features:
            # Unlike standard VMAF, CAMBI rejects sufficiently small pictures.
            # Exercise it at the actual comparison geometry, after any crop,
            # rather than rejecting a valid encode on a tiny synthetic clip.
            video = cropped_video(video, config.analysis.crop)
            width, height = video["width"], video["height"]
        with log.open("a", encoding="utf-8") as report:
            report.write(f"Synthetic preflight geometry: {width}x{height}, 3 frames\n")
        text = captured([tools["ffmpeg"], "-hide_banner", "-h", "filter=libvmaf"])
        if "libvmaf AVOptions" not in text or "ts_sync_mode" not in text:
            raise EncodeError("FFmpeg requires libvmaf and framesync ts_sync_mode support; install a compatible build")
        scratch.mkdir()
        stage_model(config.analysis, scratch)
        graph = (f"[0:v]format={VMAF_PIX_FORMAT},split[ref][dist];[dist][ref]libvmaf="
                 f"{model_filter(config.analysis)}:n_threads={threads}:n_subsample=1:"
                 "log_fmt=json:log_path=vmaf.frames.json[score]")
        command = [tools["ffmpeg"], "-hide_banner", "-nostdin", "-v", "error", "-xerror",
                   "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=24:duration=0.125",
                   "-filter_complex", graph, "-map", "[score]", "-an", "-f", "null", "-"]
        stream_process(command, scratch, log, lambda *args: None, timeout=60)
        raw, _ = load_vmaf_scores(scratch / "vmaf.frames.json", 3)
        extra_metrics(raw, config.analysis)
    except BaseException as exc:
        status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
        with log.open("a", encoding="utf-8") as report:
            report.write(f"VMAF preflight status: {status}; incomplete analysis.\n{exc}\n")
        if isinstance(exc, (EncodeError, OSError)):
            raise EncodeError(f"VMAF filter/model preflight failed before analysis: {exc}") from exc
        raise
    with log.open("a", encoding="utf-8") as report:
        report.write("VMAF preflight status: complete\n")
    shutil.rmtree(scratch)


def print_vmaf_plan(config: Config, reference: Path, ffmpeg: str, threads: int, reason: str) -> None:
    print(f"VMAF: {threads} libvmaf thread(s), {reason}. Decoding/filtering also use CPUs.", flush=True)
    print("VMAF command (in a dedicated working directory): "
          + shlex.join(vmaf_command(reference, config.output, ffmpeg, threads, config.analysis)), flush=True)
    if config.analysis.model:
        print(f"Custom VMAF model: {config.analysis.model} (staged into workdir)")
    for kind, path in vmaf_report_paths(config).items():
        print(f"VMAF {kind} report: {path}", flush=True)


def decoded_timeline(path: Path, ffprobe: str, video: dict[str, Any], work: Path,
                     log: Path, *, label: str = "", decoder_threads: int = 1,
                     cancel_event: threading.Event | None = None) -> dict[str, Any]:
    """Decode rather than trust container nb_frames/duration estimates."""
    prefix = f"VMAF {label}" if label else "VMAF"
    timestamps: list[float] = []
    last_duration = None
    last_update = 0.0
    # FFprobe defaults to a single decoder thread. Set this on the selected
    # video stream without skipping reconstruction, frames or timestamps.
    command = [ffprobe, "-v", "error", "-threads:v:0", str(decoder_threads),
               "-select_streams", "v:0", "-show_frames",
               "-show_entries", "frame=best_effort_timestamp_time,duration_time,pkt_duration_time",
               "-of", "compact=p=1:nk=0", str(path)]
    print(f"{prefix}: checking decoded frame count and timing ({decoder_threads} decoder thread(s)): {path}", flush=True)
    def frame(line: str, report: Any, elapsed: float) -> None:
        nonlocal last_duration, last_update
        if not line.startswith("frame|"):
            return
        fields = dict(item.split("=", 1) for item in line.split("|")[1:] if "=" in item)
        try:
            stamp = float(fields["best_effort_timestamp_time"])
        except (KeyError, ValueError) as exc:
            raise EncodeError(f"Cannot validate decoded frame timestamps in {path}") from exc
        if not math.isfinite(stamp) or (timestamps and stamp <= timestamps[-1]):
            raise EncodeError(f"Missing, duplicate, or reordered video timestamps in {path}")
        timestamps.append(stamp)
        # Only the final frame's duration is needed. Parse it once, after
        # the full scan, rather than constructing a Fraction for each frame.
        last_duration = fields.get("duration_time", fields.get("pkt_duration_time"))
        if elapsed - last_update >= 5:
            print(f"{prefix} timing check: {len(timestamps)} decoded frames, {elapsed:.0f}s elapsed", flush=True)
            last_update = elapsed
    stream_process(command, work, log, frame, cancel_event=cancel_event)
    if not timestamps:
        raise EncodeError(f"No decoded video frames in {path}")
    start = timestamps[0]
    normalized = [stamp - start for stamp in timestamps]
    deltas = [b - a for a, b in zip(timestamps, timestamps[1:])]
    period = statistics.median(deltas) if deltas else 1 / (rational(video.get("avg_frame_rate")) or 24)
    return {"timestamps": timestamps, "normalized": normalized, "count": len(timestamps),
            "start_time": start, "duration": normalized[-1] + (rational(last_duration) or period), "period": period,
            "minimum_frame_interval": min(deltas) if deltas else period,
            "decoder_threads": decoder_threads}


def timing_decoder_threads(cpus: int) -> tuple[int, int]:
    """Share available CPUs between the two decoders; avoid excessive frame buffering."""
    # FFmpeg decoders do not scale indefinitely; cap automatic allocations at
    # 16 threads per input to limit decoder buffers and hardware contention.
    # On a one-CPU system both checks still need at least one decoder thread.
    reference = max(1, min(16, cpus // 2))
    distorted = max(1, min(16, cpus - cpus // 2))
    return reference, distorted


def parallel_decoded_timelines(reference: Path, distorted: Path, ffprobe: str,
                               before: dict[str, Any], after: dict[str, Any],
                               work: Path, log: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate both inputs independently, with no scoring until both finish.

    Each worker owns its subprocess and diagnostic log. On either failure or
    Ctrl+C in the main thread, signal both workers before waiting for shutdown.
    """
    cancellation = threading.Event()
    inputs = (("reference", reference, before), ("distorted", distorted, after))
    logs = [work / f"vmaf-{label}-timing.log" for label, _, _ in inputs]
    for path in logs:
        path.write_text("", encoding="utf-8")
    cpus, reason = available_cpus()
    decoder_threads = timing_decoder_threads(cpus)
    print(f"VMAF: checking reference and distorted timelines in parallel "
          f"({decoder_threads[0]} + {decoder_threads[1]} decoder threads; "
          f"{cpus} available CPUs, {reason})...", flush=True)
    with log.open("a", encoding="utf-8") as report:
        report.write(f"Timing decoder threads: reference {decoder_threads[0]}, distorted {decoder_threads[1]}; "
                     f"{cpus} available CPUs ({reason}).\n")
    started = time.monotonic()
    try:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="vmaf-timing") as executor:
            futures = []
            try:
                for (label, path, video), diagnostic, count in zip(inputs, logs, decoder_threads):
                    futures.append(executor.submit(decoded_timeline, path, ffprobe, video, work, diagnostic,
                                                   label=label, decoder_threads=count, cancel_event=cancellation))
                completed, _ = wait(futures, return_when=FIRST_EXCEPTION)
                # FIRST_EXCEPTION returns early only on failure. In that case
                # raise the original exception, not the sibling's cancellation.
                for future in futures:
                    if future in completed:
                        future.result()
                original, encoded = (future.result() for future in futures)
            except BaseException:
                cancellation.set()
                for future in futures:
                    future.cancel()
                raise
        print(f"VMAF: both frame checks completed in {time.monotonic() - started:.1f}s "
              f"({original['count']} reference, {encoded['count']} distorted frames)", flush=True)
        return original, encoded
    finally:
        # Merge only after the worker threads have exited. Logs stay separate
        # on disk as well, so simultaneous stderr messages cannot interleave.
        with log.open("a", encoding="utf-8") as report:
            for (label, _, _), diagnostic in zip(inputs, logs):
                report.write(f"\nVMAF {label} decoded timeline diagnostics:\n")
                with diagnostic.open(encoding="utf-8", errors="replace") as source:
                    shutil.copyfileobj(source, report)


def validate_timelines(reference: dict[str, Any], distorted: dict[str, Any],
                       reference_video: dict[str, Any], distorted_video: dict[str, Any]) -> float:
    if reference["count"] != distorted["count"]:
        raise EncodeError(f"Incomplete VMAF comparison: decoded frame counts differ "
                          f"({reference['count']} reference, {distorted['count']} distorted)")
    tick = max(rational(reference_video.get("time_base")) or 0.000001,
               rational(distorted_video.get("time_base")) or 0.000001)
    # Never excuse a shift approaching a whole frame, even in coarse containers.
    interval = min(reference.get("minimum_frame_interval", reference["period"]),
                   distorted.get("minimum_frame_interval", distorted["period"]))
    tolerance = min(interval / 4, tick * 1.1 + 0.000002)
    for index, (a, b) in enumerate(zip(reference["normalized"], distorted["normalized"])):
        if abs(a - b) > tolerance:
            raise EncodeError(f"VMAF timing mismatch at frame {index}: {a:.6f}s vs {b:.6f}s "
                              f"(rounding tolerance {tolerance:.6f}s); no timing repair is performed")
    if abs(reference["duration"] - distorted["duration"]) > tolerance:
        raise EncodeError("VMAF video durations differ beyond container timestamp rounding")
    return tolerance


def load_vmaf_scores(path: Path, expected: int) -> tuple[dict[str, Any], list[float]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    except (OSError, ValueError) as exc:
        raise EncodeError(f"Incomplete or malformed VMAF frame report: {path}: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("frames"), list) or not raw["frames"]:
        raise EncodeError("VMAF report must contain a nonempty frame sequence")
    if len(raw["frames"]) != expected:
        raise EncodeError(f"Incomplete VMAF report: {len(raw['frames'])} scored frames; expected {expected}")
    scores = []
    rounding = 0.0
    def numeric(value: Any) -> bool:
        try:
            return type(value) in {int, float, Decimal} and math.isfinite(float(value))
        except (OverflowError, ValueError):
            return False
    for index, frame in enumerate(raw["frames"]):
        if (not isinstance(frame, dict) or type(frame.get("frameNum")) is not int
                or frame["frameNum"] != index):
            raise EncodeError("VMAF frame indices must be contiguous, unique, and start at zero")
        metrics = frame.get("metrics")
        value = metrics.get("vmaf") if isinstance(metrics, dict) else None
        if not numeric(value):
            raise EncodeError(f"VMAF frame {index} lacks a finite numeric vmaf metric")
        scores.append(float(value))
        rounding = max(rounding, float(Decimal(1).scaleb(Decimal(str(value)).as_tuple().exponent)) / 2)
    try:
        pooled = raw["pooled_metrics"]["vmaf"]["mean"]
    except (KeyError, TypeError) as exc:
        raise EncodeError("VMAF report lacks the pooled mean") from exc
    if not numeric(pooled):
        raise EncodeError("VMAF pooled mean is not a finite number")
    precision = float(Decimal(1).scaleb(Decimal(str(pooled)).as_tuple().exponent)) / 2
    if abs(statistics.fmean(scores) - float(pooled)) > rounding + precision + 1e-9:
        raise EncodeError("Calculated VMAF mean disagrees with the report's pooled mean")
    return raw, scores


def vmaf_statistics(scores: list[float], timestamps: list[float] | None = None) -> dict[str, Any]:
    if not scores or any(type(value) not in {float, int} or not math.isfinite(value) for value in scores):
        raise EncodeError("Statistics require nonempty finite numeric VMAF scores")
    if timestamps is not None and len(timestamps) != len(scores):
        raise EncodeError("VMAF score and timestamp counts differ")
    ordered = sorted(scores)
    count = len(scores)
    def percentile(q: float) -> float:
        index = (count - 1) * q
        lower, upper = math.floor(index), math.ceil(index)
        return ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower)
    lows = {}
    for label, fraction in (("0.1%", .001), ("1%", .01), ("5%", .05)):
        sample = max(1, math.ceil(count * fraction))
        lows[label] = {"mean": statistics.fmean(ordered[:sample]), "sample_count": sample}
    worst = [{"frame_index": index, "vmaf": scores[index],
              "source_timestamp_seconds": timestamps[index] if timestamps is not None else None}
             for index in sorted(range(count), key=lambda i: (scores[i], i))[:5]]
    return {"frame_count": count, "mean": statistics.fmean(scores),
            "population_standard_deviation": statistics.pstdev(scores),
            "minimum": ordered[0], "maximum": ordered[-1], "median": statistics.median(scores),
            "percentiles": {label: percentile(q) for label, q in
                            (("P0.1", .001), ("P1", .01), ("P5", .05), ("P10", .1),
                             ("P50", .5), ("P95", .95), ("P99", .99))},
            "lows": lows, "below_threshold_percentages": {
                str(threshold): sum(value < threshold for value in scores) / count * 100
                for threshold in (95, 90, 80, 70)}, "worst_frames": worst,
            "definitions": {"weighting": "Every decoded frame has equal weight; all frames scored (n_subsample=1).",
                            "standard_deviation": "Population standard deviation; variance divides by N.",
                            "percentiles": "Linear interpolation at sorted index (N - 1) * q.",
                            "lows": "Mean of lowest max(1, ceil(N * fraction)) scores; not a percentile cutoff.",
                            "thresholds": "Percentage of frames strictly below each threshold.",
                            "frame_index": "Zero-based decoded presentation order."}}


def vmaf_summary_text(summary: dict[str, Any]) -> str:
    stats = summary["statistics"]
    lines = [f"VMAF complete: {stats['frame_count']} scored frames, model {summary['model']}",
             f"Mean: {stats['mean']:.6f}; population standard deviation: {stats['population_standard_deviation']:.6f}",
             f"Minimum: {stats['minimum']:.6f}; maximum: {stats['maximum']:.6f}; median: {stats['median']:.6f}",
             "Percentile cutoffs: " + "; ".join(f"{key} {value:.6f}" for key, value in stats["percentiles"].items()),
             "Tail means (lows): " + "; ".join(f"{key} {value['mean']:.6f} (n={value['sample_count']})"
                                                 for key, value in stats["lows"].items()),
             "Frames strictly below thresholds: " + "; ".join(f"{key}: {value:.3f}%"
                                               for key, value in stats["below_threshold_percentages"].items()),
             "Worst frames (zero-based index, score, source timestamp):"]
    for frame in stats["worst_frames"]:
        stamp = frame["source_timestamp_seconds"]
        lines.append(f"  {frame['frame_index']}: {frame['vmaf']:.6f}, "
                     + (f"{stamp:.6f}s" if stamp is not None else "unavailable"))
    lines += [f"Elapsed analysis: {summary['elapsed_analysis_seconds']:.3f}s; "
              f"analysis FPS: {summary['analysis_fps']:.3f}",
              "Definitions: " + json.dumps(stats["definitions"])]
    return "\n".join(lines) + "\n"


def publish_vmaf_reports(config: Config, work: Path, log: Path, summary: dict[str, Any]) -> None:
    validate_vmaf_paths(config)
    paths = vmaf_report_paths(config)
    temporary = []
    try:
        # Stage on each destination filesystem before publishing any report.
        for kind, target in paths.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            descriptor, name = tempfile.mkstemp(prefix="." + target.name + ".", dir=target.parent)
            os.close(descriptor)
            staged = Path(name)
            temporary.append((kind, staged, target))
            if kind == "summary":
                staged.write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n", encoding="utf-8")
            else:
                shutil.copyfile(log if kind == "log" else work / "vmaf.frames.json", staged)
        validate_vmaf_paths(config)
        # Publish the completion marker (summary) last.
        for kind, staged, target in sorted(temporary, key=lambda item: item[0] == "summary"):
            publish(staged, target, config.overwrite)
    finally:
        for _, staged, _ in temporary:
            staged.unlink(missing_ok=True)


def run_vmaf(config: Config, reference: Path, reference_info: dict[str, Any],
             tools: dict[str, str], work: Path, threads: int, reason: str) -> None:
    log = work / "vmaf.log"
    started = time.monotonic()
    try:
        log.write_text("VMAF status: incomplete\nReference: " + str(reference) + "\nDistorted: "
                       + str(config.output) + "\n", encoding="utf-8")
        distorted_info = probe(config.output, tools["ffprobe"])
        check_comparison(reference_info, distorted_info, config.analysis)
        before, after = comparison_video(reference_info, config.analysis), comparison_video(distorted_info, config.analysis)
        before = cropped_video(before, config.analysis.crop)
        aspect = aspect_compatibility(before, after)
        with log.open("a", encoding="utf-8") as report:
            report.write(aspect["note"] + "\n")
        check_started = time.monotonic()
        original, encoded = parallel_decoded_timelines(reference, config.output, tools["ffprobe"],
                                                       before, after, work, log)
        frame_check_elapsed = time.monotonic() - check_started
        tolerance = validate_timelines(original, encoded, before, after)
        with log.open("a", encoding="utf-8") as report:
            report.write("Decoded frame counts and original timestamps validated. "
                         "Pairing frames by decoded presentation index on a comparison-only clock (AVTB, PTS=N); "
                         "no frames added, dropped, or repeated. Media timestamps remain unchanged.\n")
        total = original["count"]
        progress: dict[str, str] = {}
        ended = False
        def update(line: str, report: Any, elapsed: float) -> None:
            nonlocal ended
            report.write("Progress: " + line + "\n")
            if "=" not in line:
                return
            key, value = line.split("=", 1)
            progress[key] = value
            if key != "progress":
                return
            try:
                frames = max(0, int(progress.get("frame", "0")))
            except ValueError:
                frames = 0
            fps = frames / elapsed if elapsed > 0 else 0
            eta = f"{max(0, total - frames) / fps:.1f}s" if fps > 0 else "unknown"
            print(f"VMAF progress: {frames}/{total} processed frames ({min(100, frames / total * 100):.1f}%), "
                  f"{fps:.1f} FPS, elapsed {elapsed:.1f}s, ETA {eta}; scores available after finalization", flush=True)
            report.flush()
            ended = value == "end"
            progress.clear()
        stage_model(config.analysis, work)
        command = vmaf_command(reference, config.output, tools["ffmpeg"], threads, config.analysis)
        elapsed = stream_process(command, work, log, update)
        if not ended:
            raise EncodeError("Incomplete VMAF run: no final FFmpeg progress record")
        raw, scores = load_vmaf_scores(work / "vmaf.frames.json", total)
        version = captured([tools["ffmpeg"], "-version"]).splitlines()[0]
        summary = {"status": "complete", "reference_path": str(reference), "encoded_path": str(config.output),
                   "model": str(config.analysis.model) if config.analysis.model else VMAF_MODEL, "hdr_model": config.analysis.hdr, "reference_crop": config.analysis.crop, "additional_metrics": extra_metrics(raw, config.analysis), "ffmpeg_version": version, "libvmaf_version": str(raw.get("version", "unknown")),
                   "resolved_threads": threads, "thread_selection_reason": reason,
                   "comparison_pixel_format": VMAF_PIX_FORMAT, "n_subsample": 1,
                   "reference_video": before, "encoded_video": after,
                   "aspect_compatibility": aspect,
                   "frame_alignment": "decoded_presentation_index_after_timestamp_validation",
                   "decoded_reference_frame_count": total, "decoded_encoded_frame_count": encoded["count"],
                   "reference_start_time_seconds": original["start_time"],
                   "encoded_start_time_seconds": encoded["start_time"], "duration_seconds": original["duration"],
                   "elapsed_frame_check_seconds": frame_check_elapsed,
                   "frame_check_decoder_threads": {"reference": original.get("decoder_threads"),
                                                   "distorted": encoded.get("decoder_threads")},
                   "elapsed_analysis_seconds": elapsed, "elapsed_total_seconds": time.monotonic() - started,
                   "analysis_fps": total / elapsed if elapsed else 0, "command": command,
                   "conversions": ["Original decoded timelines validated with independently normalized starting timestamps.",
                                   f"Both pixel formats converted to {VMAF_PIX_FORMAT}; no resizing, FPS conversion, or tone mapping.",
                                   "Matching decoded frame indices use a comparison-only AVTB clock (PTS=N) to avoid EOF timestamp rounding loss; "
                                   "no frames added, dropped, or repeated, and media timestamps remain unchanged.",
                                   f"Container timestamp rounding tolerance: {tolerance:.9f} seconds.",
                                   "Unspecified color tags are assumed compatible; explicit conflicting tags are rejected."],
                   "grain": {"requested_level": config.analysis.grain_provenance[0] if config.analysis.grain_provenance is not None
                             else (config.film_grain if not config.vmaf_only and not config.recover_workdir else None),
                             "requested_denoise": config.analysis.grain_provenance[1] if config.analysis.grain_provenance is not None
                             else (config.film_grain_denoise if not config.vmaf_only and not config.recover_workdir else None),
                             "decoder_behavior": "Default FFmpeg software decoding with normal grain application; no grain-disabling options.",
                             "note": "Reconstructed statistical texture may differ from source noise; use metrics alongside visual evaluation."},
                   "statistics": vmaf_statistics(scores, original["timestamps"])}
        text = vmaf_summary_text(summary)
        for name, metric in summary["additional_metrics"].items():
            text += f"{name}: mean {metric['mean']:.6f}, min {metric['minimum']:.6f}, max {metric['maximum']:.6f}\n"
        with log.open("a", encoding="utf-8") as report:
            report.write("VMAF status: complete\n" + text + "Reproducibility metadata:\n"
                         + json.dumps(summary, indent=2, allow_nan=False) + "\n")
        publish_vmaf_reports(config, work, log, summary)
        print(text, end="", flush=True)
        for kind, path in vmaf_report_paths(config).items():
            print(f"Saved VMAF {kind}: {path}", flush=True)
    except BaseException as exc:
        status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
        with log.open("a", encoding="utf-8") as report:
            report.write(f"VMAF status: {status}; incomplete analysis, no completed quality result published.\n{exc}\n")
        raise

