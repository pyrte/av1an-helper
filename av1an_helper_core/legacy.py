"""Legacy for av1an helper."""
from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive integer") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def vmaf_thread_option(value: str) -> str | int:
    if value.lower() in {"auto", "max"}:
        return value.lower()
    number = positive_int(value)
    if number > 2**32 - 1:
        raise argparse.ArgumentTypeError("must fit libvmaf's unsigned 32-bit thread count")
    return number


def audio_bitrate(value: str) -> int | None:
    if value.lower() == "auto":
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kKmM]?)", value)
    if not match:
        raise argparse.ArgumentTypeError("use auto or a bitrate such as 192k")
    scale = {"": 1, "k": 1000, "m": 1_000_000}[match[2].lower()]
    number = Decimal(match[1]) * scale
    if number != number.to_integral_value() or number <= 0:
        raise argparse.ArgumentTypeError("bitrate must be a positive whole number of bits/s")
    return int(number)


def audio_track_selection(value: str) -> tuple[int, ...] | None:
    value = value.strip().lower()
    if value == "all":
        return None
    if value == "none":
        return ()
    parts = value.split(",")
    if not parts or any(not re.fullmatch(r"[0-9]+", part.strip()) for part in parts):
        raise argparse.ArgumentTypeError("use all, none, or comma-separated audio indices such as 0,2")
    indices = tuple(int(part.strip()) for part in parts)
    if len(set(indices)) != len(indices):
        raise argparse.ArgumentTypeError("audio track indices must be unique")
    return indices


def decimal_quality(value: str) -> Decimal:
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("must be a finite quality number") from exc
    if not number.is_finite():
        raise argparse.ArgumentTypeError("must be a finite quality number")
    return number


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Encode AV1 with one-pass quality or two-pass VBR, grain synthesis, Opus VBR audio, and optional full-video VMAF.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
        epilog="Quality and speed numbers are encoder-specific. Audio indices are zero-based, "
               "counting only audio tracks; selected tracks follow the listed order. "
               "Opus mode rejects unknown or unsupported speaker layouts before video encoding.",
    )
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("-i", "--input", type=Path, help="input media file or directory")
    inputs.add_argument("--input-dir", type=Path, help="explicit input directory for a batch")
    outputs = parser.add_mutually_exclusive_group(required=True)
    outputs.add_argument("-o", "--output", type=Path, help="output file or directory; a new path without an extension means a directory")
    outputs.add_argument("--output-dir", type=Path, help="explicit output directory, created as needed")
    parser.add_argument("--recursive", action="store_true", help="scan input subdirectories and preserve their structure in the output directory")
    parser.add_argument("--output-format", choices=("mkv", "webm", "mp4"), help="container for directory outputs (default mkv)")
    parser.add_argument("--output-suffix", help="append to source stems for directory outputs (default .av1; use an empty string to keep stems)")
    parser.add_argument("--fail-fast", action="store_true", help="stop a directory batch on its first failed file; otherwise continue and report failures")
    parser.add_argument("--encoder", choices=("svt-av1", "libaom"), default="svt-av1")
    parser.add_argument("--speed", type=int, help="SVT preset 0..13 (default 6); libaom speed 0..6 (default 4)")
    parser.add_argument("--mode", choices=("crf", "vbr"), default="crf", help="crf: one pass; vbr: two passes")
    parser.add_argument("--crf", type=decimal_quality, help="required in crf mode; SVT 1..70 in 0.25 steps; libaom integer 0..63")
    parser.add_argument("--video-bitrate", type=positive_int, help="required in vbr mode, in kbps (video only)")
    parser.add_argument("--film-grain", type=int, default=0, metavar="0..50",
                        help="native source grain estimation/synthesis level; 0 = off; levels are encoder-specific")
    parser.add_argument("--film-grain-denoise", type=int, choices=(0, 1), default=0,
                        help="apply the dedicated grain denoiser to encoded source frames; 1 requires positive --film-grain")
    parser.add_argument("--disable-temporal-filtering", action="store_true",
                        help="SVT-AV1 only: disable temporal filtering for alternate-reference and key frames")
    parser.add_argument("--audio", choices=("copy", "opus"), default="copy")
    parser.add_argument("--audio-tracks", type=audio_track_selection, default="all", metavar="all|none|0,2",
                        help="original audio tracks to keep, in listed order; zero-based audio indices; "
                             "batches match titles/languages after structure changes, falling back to all "
                             "tracks in each missing track's language")
    parser.add_argument("--audio-bitrate", type=audio_bitrate, default="auto", help="Opus bitrate per track; auto = 64 kbps per channel")
    parser.add_argument("--opus-remap-surround", action="store_true",
                        help="allow 5.0(side)/5.1(side) -> standard 5.0/5.1; relabel side channels as back channels without mixing")
    parser.add_argument("--workers", type=int, default=0, help="av1an parallel workers; 0 = automatic")
    parser.add_argument("--threads", type=positive_int, default=2,
                        help="per-worker SVT --lp parallelism level (1..6 on recent versions), or libaom thread count (1..64); default: 2")
    parser.add_argument("--pix-format", choices=("yuv420p", "yuv420p10le"), default="yuv420p10le")
    parser.add_argument("--chunk-method", choices=("hybrid", "select", "segment", "bestsource", "lsmash", "ffms2", "dgdecnv"), help="otherwise let av1an select an available method")
    parser.add_argument("--concat", choices=("auto", "mkvmerge", "ffmpeg"), default="auto",
                        help="chunk concatenation; auto prefers mkvmerge for Matroska when installed")
    parser.add_argument("--dry-run", action="store_true", help="probe and show commands without encoding or writing files")
    parser.add_argument("--overwrite", action="store_true", help="replace verified outputs and completed reports; --vmaf-only replaces reports only")
    parser.add_argument("--keep-temp", action="store_true", help="keep working files on success; failures always keep them")
    parser.add_argument("--vmaf", action="store_true", help="compare every frame of the verified output with the reference using libvmaf")
    parser.add_argument("--vmaf-only", action="store_true", help="analyze existing -i and -o without encoding or modifying media; implies --vmaf")
    parser.add_argument("--vmaf-threads", type=vmaf_thread_option, metavar="auto|max|N",
                        help="libvmaf workers: auto (default) = workers * threads capped at available CPUs; automatic workers use all CPUs")
    parser.add_argument("--vmaf-log", type=Path, help="readable report path; default <output-stem>.vmaf.log; JSON reports share its base")
    reuse = parser.add_mutually_exclusive_group()
    reuse.add_argument("--recover-workdir", type=Path,
                        help="verify/repair/publish encoded output from a retained working directory without running encoders; audio options must match the previous run")
    reuse.add_argument("--resume-workdir", type=Path,
                       help="retry concatenation from completed retained av1an chunks; use the previous input and video/audio settings")
    return parser



def request_from_args(args: argparse.Namespace):
    """Normalize the old grammar while retaining its validation exceptions."""
    from .encoders import validate_video
    from .models import (AudioOptions, BatchOptions, CrfQuality, EncodeError,
                         EncodeRequest, ExecutionOptions, InputSpec, OutputSpec,
                         PublishOptions, RecoverRequest, RecoverySettings,
                         ResumeRequest, TargetBitrate, VideoOptions, VmafOptions,
                         VmafRequest)
    vmaf = args.vmaf or args.vmaf_only
    if not vmaf and (args.vmaf_threads is not None or args.vmaf_log is not None):
        raise EncodeError("--vmaf-threads and --vmaf-log require --vmaf or --vmaf-only")
    if args.vmaf_only and (args.recover_workdir or args.resume_workdir):
        raise EncodeError("--vmaf-only cannot be combined with recovery or resume")
    speed = args.speed if args.speed is not None else (6 if args.encoder == "svt-av1" else 4)
    video = VideoOptions(args.encoder, speed, None, args.pix_format, args.film_grain, args.film_grain_denoise,
                         args.disable_temporal_filtering)
    if args.disable_temporal_filtering and (args.recover_workdir or args.vmaf_only):
        raise EncodeError("--disable-temporal-filtering requires encoding or resume, not recovery or VMAF-only analysis")
    validate_video(video, require_rate=False)
    if args.recover_workdir and (args.film_grain or args.film_grain_denoise):
        raise EncodeError("Recovery preserves existing grain without encoding; omit --film-grain and --film-grain-denoise")
    if not args.recover_workdir and not args.vmaf_only:
        if args.mode == "crf":
            if args.crf is None:
                raise EncodeError("--mode crf requires --crf")
            if args.video_bitrate is not None:
                raise EncodeError("--video-bitrate is only valid with --mode vbr")
            rate = CrfQuality(args.crf)
        else:
            if args.video_bitrate is None:
                raise EncodeError("--mode vbr requires --video-bitrate in kbps")
            if args.crf is not None:
                raise EncodeError("--crf is only valid with --mode crf")
            rate = TargetBitrate(args.video_bitrate)
        from dataclasses import replace
        video = replace(video, rate=rate)
        validate_video(video)
    if args.workers < 0:
        raise EncodeError("--workers must be 0 or a positive integer")
    if not 1 <= args.threads <= 64:
        raise EncodeError("--threads must be between 1 and 64")
    if not args.vmaf_only and args.audio == "copy" and args.audio_bitrate is not None:
        raise EncodeError("--audio-bitrate requires --audio opus")
    if not args.vmaf_only and args.opus_remap_surround and args.audio != "opus":
        raise EncodeError("--opus-remap-surround requires --audio opus")
    source = InputSpec(args.input_dir or args.input, args.input_dir is not None)
    destination = OutputSpec(args.output_dir or args.output,
                             True if args.output_dir is not None else None,
                             args.output_format, args.output_suffix)
    publication = PublishOptions(args.dry_run, args.overwrite, args.keep_temp)
    execution = ExecutionOptions(args.workers, args.threads, args.chunk_method, args.concat)
    audio = AudioOptions(args.audio, args.audio_bitrate, args.audio_tracks, args.opus_remap_surround)
    analysis = VmafOptions(args.vmaf_threads if args.vmaf_threads is not None else "auto", args.vmaf_log) if vmaf else None
    batch = BatchOptions(args.recursive, args.fail_fast)
    if args.vmaf_only:
        # Directory comparisons were never supported, including explicit output-dir.
        if args.input_dir is not None or args.output_dir is not None:
            raise EncodeError("--vmaf-only requires specific reference and existing distorted video files")
        if args.output_suffix is not None:
            raise EncodeError("--output-suffix requires an output directory")
        return VmafRequest(source.path, destination.path, analysis, publication, execution, batch, args.output_format)
    if args.recover_workdir:
        if args.input_dir is not None:
            raise EncodeError("--recover-workdir requires a specific input file")
        return RecoverRequest(args.recover_workdir, publication, analysis,
                              settings=RecoverySettings(source.path, destination, audio, batch=batch))
    settings = EncodeRequest(source, destination, video, audio, execution, publication, analysis, batch)
    if args.resume_workdir:
        return ResumeRequest(args.resume_workdir, publication, analysis, settings=settings)
    return settings


def plan_jobs(args: argparse.Namespace):
    from .planning import plan_request
    return list(plan_request(request_from_args(args)).jobs)


def get_config(args: argparse.Namespace):
    """Legacy file-only configuration helper used by the regression suite."""
    from dataclasses import replace
    from .models import EncodeRequest, OutputSpec
    from .planning import plan_request
    request = request_from_args(args)
    import os
    source, destination = args.input.expanduser().resolve(), args.output.expanduser().resolve()
    if source.is_file() and (source == destination or (
            destination.exists() and os.path.samefile(source, destination))):
        from .models import EncodeError
        raise EncodeError("Input and output must be different files")
    if isinstance(request, EncodeRequest):
        request = replace(request, destination=OutputSpec(args.output, directory=False))
    return plan_request(request).jobs[0]
