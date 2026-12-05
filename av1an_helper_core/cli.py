"""Command-specific CLI and the unchanged legacy argument grammar."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from . import legacy
from .models import (AudioOptions, BatchOptions, CrfQuality, EncodeError, EncodeRequest,
                     ExecutionOptions, InputSpec, OutputSpec, PublishOptions, RecoverRequest,
                     Request, ResumeRequest, TargetBitrate, VideoOptions, VmafOptions, VmafRequest)
from .planning import plan_request
from .workflows import run_plan

COMMANDS = {"encode", "vmaf", "resume", "recover"}


def worker_option(value: str) -> int:
    if value.lower() == "auto" or value == "0":
        return 0
    return legacy.positive_int(value)


def add_publication(parser: argparse.ArgumentParser, reports_only: bool = False, full_help: bool = True) -> None:
    parser.add_argument("--dry-run", action="store_true", help="probe and preview without writing files")
    parser.add_argument("--overwrite", action="store_true",
                        help="replace completed reports" if reports_only else "replace verified outputs and completed reports")
    parser.add_argument("--keep-temp", action="store_true",
                        help="keep working files on success; failures always retain them" if full_help else argparse.SUPPRESS)


def add_analysis(parser: argparse.ArgumentParser, full_help: bool = True) -> None:
    parser.add_argument("--vmaf", action="store_true", help="analyze every frame after verified media is published")
    parser.add_argument("--vmaf-threads", type=legacy.vmaf_thread_option, metavar="auto|max|N",
                        help="libvmaf threads; auto uses the saved/current encoding resource budget" if full_help else argparse.SUPPRESS)
    parser.add_argument("--vmaf-log", type=Path,
                        help="readable report path; JSON reports share its base" if full_help else argparse.SUPPRESS)


def make_parser(full_help: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Encode AV1, compare existing videos, or reuse a retained encoding run.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n"
               "  %(prog)s encode input.mkv -o output.mkv --crf 28\n"
               "  %(prog)s vmaf original.mkv encoded.mkv\n"
               "  %(prog)s resume /path/to/workdir --concat ffmpeg\n"
               "  %(prog)s recover /path/to/workdir -o repaired.mkv\n\n"
               "Legacy commands using -i/--input and -o/--output remain supported.\n"
               "Run encode --help-all for all encoding options.")
    commands = parser.add_subparsers(dest="command", required=True)
    encode = commands.add_parser("encode", help="encode a file or directory", epilog="Batch and advanced options: encode --help-all.")
    encode.add_argument("input", type=Path, help="existing media file or directory")
    outputs = encode.add_mutually_exclusive_group(required=True)
    outputs.add_argument("-o", "--output", type=Path, help="explicit .mkv, .webm, or .mp4 output file")
    outputs.add_argument("--output-dir", type=Path, help="output directory; default naming: <stem>.av1.mkv")
    rate = encode.add_mutually_exclusive_group(required=True)
    rate.add_argument("--crf", type=legacy.decimal_quality, help="one-pass quality; SVT 1..70 in 0.25 steps; libaom integer 0..63")
    rate.add_argument("--video-bitrate", type=legacy.positive_int, metavar="KBPS", help="two-pass target video bitrate in integer kbps")
    encode.add_argument("--encoder", choices=("svt-av1", "libaom"), default="svt-av1", help="encoder (default: svt-av1)")
    encode.add_argument("--speed", type=int, help="SVT preset 0..13 (default: 6); libaom speed 0..6 (default: 4)")
    encode.add_argument("--workers", type=worker_option, default=0, metavar="auto|N",
                        help="parallel av1an workers (default: auto; 0 also means auto); set explicitly to override automatic selection")
    encode.add_argument("--threads", type=legacy.positive_int, default=2,
                        help="per-worker SVT --lp parallelism level (1..6 on recent versions), or libaom thread count (1..64); default: 2")
    encode.add_argument("--audio", choices=("copy", "opus"), default="copy", help="kept audio track handling (default: copy)")
    encode.add_argument("--audio-tracks", type=legacy.audio_track_selection, default="all", metavar="all|none|0,2",
                        help="zero-based audio indices in output order (default: all); batches match titles/languages "
                             "after structure changes, falling back to all tracks in each missing track's language")
    encode.add_argument("--audio-bitrate", type=legacy.audio_bitrate, default="auto", metavar="auto|192k",
                        help="Opus bits/s per track; auto = 64 kbps per channel")
    batch = encode.add_argument_group("batch options")
    advanced = encode.add_argument_group("advanced encoding options")
    def help_text(text: str) -> str:
        return text if full_help else argparse.SUPPRESS
    batch.add_argument("--recursive", action="store_true", help=help_text("scan subdirectories and preserve their structure"))
    batch.add_argument("--output-format", choices=("mkv", "webm", "mp4"), help=help_text("directory output container (default: mkv)"))
    batch.add_argument("--output-suffix", help=help_text("directory output stem suffix (default: .av1; '' keeps the original stem)"))
    batch.add_argument("--fail-fast", action="store_true", help=help_text("stop a batch on its first failure"))
    advanced.add_argument("--film-grain", type=int, default=0, metavar="0..50", help=help_text("native encoder-specific grain level (default: 0/off)"))
    advanced.add_argument("--grain-denoise", action="store_true", help=help_text("denoise the encoded base; requires positive --film-grain"))
    advanced.add_argument("--disable-temporal-filtering", action="store_true",
                          help=help_text("SVT-AV1 only: disable temporal filtering for alternate-reference and key frames"))
    advanced.add_argument("--opus-remap-surround", action="store_true", help=help_text("explicitly relabel side surround channels as back channels without mixing"))
    advanced.add_argument("--bit-depth", type=int, choices=(8, 10), default=10, help=help_text("YUV 4:2:0 output bit depth (default: 10)"))
    advanced.add_argument("--chunk-method", choices=("hybrid", "select", "segment", "bestsource", "lsmash", "ffms2", "dgdecnv"), help=help_text("otherwise let av1an choose an available method"))
    advanced.add_argument("--concat", choices=("auto", "mkvmerge", "ffmpeg"), default="auto", help=help_text("chunk muxer; auto prefers mkvmerge for Matroska"))
    add_analysis(encode, full_help)
    add_publication(encode, full_help=full_help)
    encode.add_argument("--help-all", action="help", help="show all batch and advanced options")
    vmaf = commands.add_parser("vmaf", help="compare every frame of two existing files")
    vmaf.add_argument("reference", type=Path)
    vmaf.add_argument("distorted", type=Path)
    vmaf.add_argument("--threads", type=legacy.vmaf_thread_option, default="auto", metavar="auto|max|N", help="libvmaf threads (default: available CPUs)")
    vmaf.add_argument("--vmaf-log", type=Path, help="readable report path; default beside distorted media")
    add_publication(vmaf, reports_only=True)
    for name, description in (("resume", "retry concatenation after all chunks finish"), ("recover", "repair and publish an assembled encode")):
        reuse = commands.add_parser(name, help=description,
                                    description=description + "; load settings from helper-state.json. Old workdirs use the legacy syntax.")
        reuse.add_argument("workdir", type=Path)
        reuse.add_argument("-o", "--output", type=Path, help="override saved output file (container must stay the same)")
        if name == "resume":
            reuse.add_argument("--concat", choices=("auto", "mkvmerge", "ffmpeg"), help="override the saved chunk muxer")
        add_analysis(reuse)
        add_publication(reuse)
    return parser


def publication(args: argparse.Namespace) -> PublishOptions:
    return PublishOptions(args.dry_run, args.overwrite, args.keep_temp)


def analysis(args: argparse.Namespace) -> VmafOptions | None:
    if not args.vmaf:
        if args.vmaf_threads is not None or args.vmaf_log is not None:
            raise EncodeError("--vmaf-threads and --vmaf-log require --vmaf")
        return None
    return VmafOptions(args.vmaf_threads if args.vmaf_threads is not None else "auto", args.vmaf_log)


def parse_request(argv: list[str]) -> Request:
    """Parse without reading the filesystem; select legacy grammar by the first token."""
    if argv and argv[0] not in COMMANDS and argv[0] not in {"-h", "--help"}:
        return legacy.request_from_args(legacy.make_parser().parse_args(argv))
    args = make_parser(full_help=len(argv) > 1 and argv[0] == "encode" and "--help-all" in argv[1:]).parse_args(argv)
    publish = publication(args)
    if args.command == "vmaf":
        return VmafRequest(args.reference, args.distorted, VmafOptions(args.threads, args.vmaf_log), publish)
    vmaf = analysis(args)
    if args.command == "resume":
        return ResumeRequest(args.workdir, publish, vmaf, args.output, args.concat)
    if args.command == "recover":
        return RecoverRequest(args.workdir, publish, vmaf, args.output)
    speed = args.speed if args.speed is not None else (6 if args.encoder == "svt-av1" else 4)
    rate = CrfQuality(args.crf) if args.crf is not None else TargetBitrate(args.video_bitrate)
    video = VideoOptions(args.encoder, speed, rate, "yuv420p10le" if args.bit_depth == 10 else "yuv420p",
                         args.film_grain, int(args.grain_denoise), args.disable_temporal_filtering)
    audio = AudioOptions(args.audio, args.audio_bitrate, args.audio_tracks, args.opus_remap_surround)
    execution = ExecutionOptions(args.workers, args.threads, args.chunk_method, args.concat)
    destination = OutputSpec(args.output_dir or args.output, args.output_dir is not None, args.output_format, args.output_suffix)
    return EncodeRequest(InputSpec(args.input), destination, video, audio, execution, publish, vmaf,
                         BatchOptions(args.recursive, args.fail_fast))


def main(argv: list[str] | None = None) -> int:
    try:
        request = parse_request(list(sys.argv[1:] if argv is None else argv))
        plan = plan_request(request)
    except KeyboardInterrupt:
        print("\nInput planning interrupted.", file=sys.stderr)
        return 130
    except (EncodeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return run_plan(plan)
