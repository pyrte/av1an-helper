"""Command-specific CLI and the unchanged legacy argument grammar."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import shutil
from pathlib import Path
import sys

from . import legacy, test_scenes
from .models import (AudioOptions, BatchOptions, CrfQuality, EncodeError, EncodeRequest,
                     ExecutionOptions, InputSpec, OutputSpec, PublishOptions, RecoverRequest,
                     Request, ResumeRequest, TargetBitrate, VideoOptions, VmafOptions, VmafRequest)
from .planning import plan_request
from .encoders import SVT_TUNING
from .hdr import COLOR_NAMES, HDR_MODES
from .workflows import run_plan

COMMANDS = {"encode", "vmaf", "resume", "recover", "inspect", "tools"}

@dataclass(frozen=True)
class InspectRequest:
    path: Path


@dataclass(frozen=True)
class ToolsRequest:
    options: argparse.Namespace

def encoder_param(value: str) -> tuple[str, str]:
    key, sep, setting = value.partition("=")
    if not sep or not key or not setting:
        raise argparse.ArgumentTypeError("use NAME=VALUE")
    return key.removeprefix("--"), setting

def audio_track_mode(value: str) -> tuple[int, str, int | None]:
    index, sep, action = value.partition("=")
    mode, colon, bitrate = action.partition(":")
    if not sep or not index.isdecimal() or mode not in {"copy", "opus"} or mode == "copy" and colon:
        raise argparse.ArgumentTypeError("use OUTPUT_INDEX=copy or OUTPUT_INDEX=opus[:192k]")
    return int(index), mode, legacy.audio_bitrate(bitrate) if colon else None

def metric_list(value: str) -> tuple[str, ...]:
    names = tuple(value.lower().split(","))
    if not names or len(set(names)) != len(names) or not set(names) <= {"vmaf", "vmaf-hdr", "psnr", "ssim", "cambi"} or {"vmaf", "vmaf-hdr"} <= set(names):
        raise argparse.ArgumentTypeError("use comma-separated vmaf or vmaf-hdr,psnr,ssim,cambi")
    return names

def add_metric_options(parser, full_help=True):
    help_text = lambda s: s if full_help else argparse.SUPPRESS
    parser.add_argument("--metrics", type=metric_list, help=help_text("comma-separated vmaf, vmaf-hdr, psnr, ssim, cambi; VMAF is always included"))
    parser.add_argument("--vmaf-model", type=Path, help=help_text("custom libvmaf JSON model (required for vmaf-hdr)"))
    parser.add_argument("--vmaf-hdr", action="store_true", help=help_text("use a user-provided HDR VMAF model with matching PQ inputs"))

def make_analysis(args, threads, log, crop=None):
    metrics = args.metrics or ()
    hdr = args.vmaf_hdr or "vmaf-hdr" in metrics
    if hdr and "vmaf" in metrics:
        raise EncodeError("Choose either SDR VMAF or HDR VMAF")
    model = args.vmaf_model.expanduser().resolve() if args.vmaf_model else None
    if hdr and model is None:
        raise EncodeError("HDR VMAF requires --vmaf-model pointing to a compatible HDR JSON model")
    if model and not model.is_file():
        raise EncodeError(f"VMAF model file not found: {model}")
    return VmafOptions(threads, log, model=model, hdr=hdr,
                       features=tuple(n for n in metrics if n in {"psnr", "ssim", "cambi"}), crop=crop)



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
    add_metric_options(parser, full_help)


def make_parser(full_help: bool = False, focus: str | None = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Encode AV1, inspect media, compare videos, reuse a retained run, or create test scenes.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Examples:\n"
               "  %(prog)s encode input.mkv -o output.mkv --crf 28\n"
               "  %(prog)s vmaf original.mkv encoded.mkv\n"
               "  %(prog)s resume /path/to/workdir --concat ffmpeg\n"
               "  %(prog)s recover /path/to/workdir -o repaired.mkv\n"
               "  %(prog)s tools input.mkv --auto 5 --strategy varied -o test-scenes\n\n"
               "Legacy commands using -i/--input and -o/--output remain supported.\n"
               "Run encode --help-all for all encoding options.")
    commands = parser.add_subparsers(dest="command", required=True)
    encode = commands.add_parser("encode", help="encode a file or directory", epilog="Use encode --help-all for all options.")
    source = encode.add_argument_group("input and output")
    source.add_argument("input", type=Path, help="existing media file or directory")
    outputs = source.add_mutually_exclusive_group(required=True)
    outputs.add_argument("-o", "--output", type=Path, help="explicit .mkv, .webm, or .mp4 output file")
    outputs.add_argument("--output-dir", type=Path, help="output directory; default naming: <stem>.av1.mkv")
    section = "general"
    def help_text(text: str) -> str:
        return text if full_help or focus == section else argparse.SUPPRESS
    source.add_argument("--output-format", choices=("mkv", "webm", "mp4"), help=help_text("directory output container (default: mkv)"))
    source.add_argument("--output-suffix", help=help_text("directory output stem suffix (default: .av1)"))
    section = "encoder"
    video = encode.add_argument_group("video encoding")
    rate = video.add_mutually_exclusive_group(required=True)
    rate.add_argument("--crf", type=legacy.decimal_quality, help="one-pass quality; SVT 1..70 in 0.25 steps; libaom integer 0..63")
    rate.add_argument("--video-bitrate", type=legacy.positive_int, metavar="KBPS", help="two-pass target video bitrate in integer kbps")
    video.add_argument("--encoder", choices=("svt-av1", "svt-av1-hdr", "libaom"), default="svt-av1", help="encoder build (default: svt-av1)")
    video.add_argument("--speed", "--preset", type=int, help="encoder speed/preset (defaults: SVT 6, SVT-HDR 4, libaom 4)")
    video.add_argument("--tune", type=int, help="SVT tune; 0 visual quality, 6 film grain on recent SVT-AV1-HDR")
    video.add_argument("--bit-depth", type=int, choices=(8, 10), default=10, help=help_text("YUV 4:2:0 output bit depth (default: 10)"))
    tuning = encode.add_argument_group("advanced SVT tuning")
    tuning.add_argument("--encoder-param", type=encoder_param, action="append", default=[], metavar="NAME=VALUE", help=help_text("repeatable validated SVT tuning override"))
    for flag in sorted(SVT_TUNING):
        tuning.add_argument("--" + flag, dest="svt_" + flag.replace("-", "_"), help=help_text(f"SVT {flag}; range {SVT_TUNING[flag][0]}..{SVT_TUNING[flag][1]} (build-dependent)"))
    section = "hdr"
    hdr = encode.add_argument_group("HDR and color metadata")
    hdr.add_argument("--hdr", choices=sorted(HDR_MODES), default="auto", help="detect and preserve HDR, or explicitly select HDR format (no tone mapping)")
    hdr.add_argument("--dolby-vision-rpu", help=help_text("auto or prepared RPU path (single-chunk MKV only)"))
    hdr.add_argument("--hdr10plus-json", help=help_text("auto or prepared per-frame HDR10+ JSON (single-chunk MKV only)"))
    for flag in sorted(COLOR_NAMES):
        hdr.add_argument("--" + flag, help=help_text("override detected " + flag))
    section = "encoder"
    image = encode.add_argument_group("image processing")
    image.add_argument("--crop", metavar="auto|W:H:X:Y", help="crop black bars using conservative detection or an explicit rectangle")
    image.add_argument("--film-grain", type=int, default=0, metavar="0..50", help=help_text("native encoder-specific grain level (default: 0/off)"))
    image.add_argument("--grain-denoise", action="store_true", help=help_text("denoise the encoded base; requires positive --film-grain"))
    image.add_argument("--disable-temporal-filtering", action="store_true", help=help_text("SVT only: disable temporal and keyframe filtering"))
    image.add_argument("--temporal-filtering", choices=("auto", "off", "on"), default="auto", help=help_text("explicit SVT filtering override"))
    section = "general"
    resources = encode.add_argument_group("performance and chunking")
    resources.add_argument("--workers", type=worker_option, default=0, metavar="auto|N", help="parallel av1an workers (default: auto)")
    resources.add_argument("--threads", type=legacy.positive_int, default=2, help="per-worker SVT parallelism level or libaom thread count (default: 2)")
    resources.add_argument("--chunk-method", choices=("hybrid", "select", "segment", "bestsource", "lsmash", "ffms2", "dgdecnv"), help=help_text("otherwise let av1an choose"))
    resources.add_argument("--split-method", choices=("av-scenechange", "none"), help=help_text("scene splitting strategy"))
    resources.add_argument("--extra-split", type=int, metavar="FRAMES", help=help_text("extra split length in frames; 0 disables extra splitting"))
    resources.add_argument("--scenes", type=Path, help=help_text("save or reuse scene detection JSON (single input only)"))
    resources.add_argument("--concat", choices=("auto", "mkvmerge", "ffmpeg"), default="auto", help=help_text("chunk muxer; auto prefers mkvmerge for Matroska"))
    audio = encode.add_argument_group("audio")
    audio.add_argument("--audio", choices=("copy", "opus"), default="copy", help="kept audio track handling (default: copy)")
    audio.add_argument("--audio-tracks", type=legacy.audio_track_selection, default="all", metavar="all|none|0,2", help="zero-based audio indices in output order (default: all); batches match titles/languages, falling back to all tracks in each missing track's language")
    audio.add_argument("--audio-bitrate", type=legacy.audio_bitrate, default="auto", metavar="auto|192k", help="Opus bits/s per track; auto = 64 kbps per channel")
    audio.add_argument("--audio-track-mode", type=audio_track_mode, action="append", default=[], metavar="INDEX=MODE[:BITRATE]", help=help_text("override individual zero-based output audio tracks; e.g. 0=copy, 1=opus:192k (repeat separately)"))
    audio.add_argument("--opus-remap-surround", action="store_true", help=help_text("explicitly relabel side surrounds as back channels"))
    add_analysis(encode.add_argument_group("quality analysis"), full_help)
    batch = encode.add_argument_group("batch processing")
    batch.add_argument("--recursive", action="store_true", help=help_text("scan subdirectories and preserve their structure"))
    batch.add_argument("--fail-fast", action="store_true", help=help_text("stop a batch on its first failure"))
    add_publication(encode.add_argument_group("execution and publication"), full_help=full_help)
    encode.add_argument("--help-all", action="help", help="show every option")
    encode.add_argument("--help-hdr", action="help", help="show detailed HDR and encoding options")
    encode.add_argument("--help-encoder", action="help", help="show detailed encoder options")
    inspect = commands.add_parser("inspect", help="inspect source video, color metadata and audio tracks")
    inspect.add_argument("path", type=Path)
    vmaf = commands.add_parser("vmaf", help="compare every frame of two existing files")
    vmaf.add_argument("reference", type=Path)
    vmaf.add_argument("distorted", type=Path)
    vmaf.add_argument("--threads", type=legacy.vmaf_thread_option, default="auto", metavar="auto|max|N", help="libvmaf threads (default: available CPUs)")
    vmaf.add_argument("--vmaf-log", type=Path, help="readable report path; default beside distorted media")
    add_metric_options(vmaf)
    vmaf.add_argument("--crop", help="manual crop of reference only (W:H:X:Y)")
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
    scene_tools = commands.add_parser("tools", help="create source-quality test scenes")
    test_scenes.add_arguments(scene_tools)
    return parser


def publication(args: argparse.Namespace) -> PublishOptions:
    return PublishOptions(args.dry_run, args.overwrite, args.keep_temp)


def analysis(args: argparse.Namespace) -> VmafOptions | None:
    if not (args.vmaf or args.metrics or args.vmaf_hdr):
        if args.vmaf_threads is not None or args.vmaf_log is not None or args.vmaf_model is not None:
            raise EncodeError("--vmaf-threads and --vmaf-log require --vmaf")
        return None
    return make_analysis(args, args.vmaf_threads if args.vmaf_threads is not None else "auto", args.vmaf_log)


def parse_request(argv: list[str]) -> Request | InspectRequest | ToolsRequest:
    """Parse without reading the filesystem; select legacy grammar by the first token."""
    if argv and argv[0] not in COMMANDS and argv[0] not in {"-h", "--help"}:
        return legacy.request_from_args(legacy.make_parser().parse_args(argv))
    focus = ("hdr" if "--help-hdr" in argv[1:] else "encoder" if "--help-encoder" in argv[1:] else None) if argv and argv[0] == "encode" else None
    args = make_parser(full_help=bool(argv and argv[0] == "encode" and "--help-all" in argv[1:]), focus=focus).parse_args(argv)
    if args.command == "inspect":
        return InspectRequest(args.path)
    if args.command == "tools":
        return ToolsRequest(args)
    publish = publication(args)
    if args.command == "vmaf":
        return VmafRequest(args.reference, args.distorted, make_analysis(args, args.threads, args.vmaf_log, args.crop), publish)
    vmaf = analysis(args)
    if args.command == "resume":
        return ResumeRequest(args.workdir, publish, vmaf, args.output, args.concat)
    if args.command == "recover":
        return RecoverRequest(args.workdir, publish, vmaf, args.output)
    speed = args.speed if args.speed is not None else (6 if args.encoder == "svt-av1" else 4)
    rate = CrfQuality(args.crf) if args.crf is not None else TargetBitrate(args.video_bitrate)
    video = VideoOptions(args.encoder, speed, rate, "yuv420p10le" if args.bit_depth == 10 else "yuv420p",
                         args.film_grain, int(args.grain_denoise), args.disable_temporal_filtering,
                         tune=args.tune, temporal_filtering=args.temporal_filtering,
                         encoder_params=tuple(args.encoder_param) + tuple((flag, getattr(args, "svt_" + flag.replace("-", "_"))) for flag in sorted(SVT_TUNING) if getattr(args, "svt_" + flag.replace("-", "_")) is not None),
                         hdr_mode=args.hdr, color_params=tuple((flag, getattr(args, flag.replace("-", "_"))) for flag in sorted(COLOR_NAMES) if getattr(args, flag.replace("-", "_")) is not None),
                         crop=args.crop, dolby_vision_rpu=args.dolby_vision_rpu, hdr10plus_json=args.hdr10plus_json)
    audio = AudioOptions(args.audio, args.audio_bitrate, args.audio_tracks, args.opus_remap_surround, tuple(args.audio_track_mode))
    execution = ExecutionOptions(args.workers, args.threads, args.chunk_method, args.concat, args.split_method, args.extra_split, args.scenes)
    destination = OutputSpec(args.output_dir or args.output, args.output_dir is not None, args.output_format, args.output_suffix)
    return EncodeRequest(InputSpec(args.input), destination, video, audio, execution, publish, vmaf,
                         BatchOptions(args.recursive, args.fail_fast))


def main(argv: list[str] | None = None) -> int:
    try:
        request = parse_request(list(sys.argv[1:] if argv is None else argv))
        if isinstance(request, ToolsRequest):
            return test_scenes.run_args(request.options)
        if isinstance(request, InspectRequest):
            from .media import probe, streams
            from .hdr import classify, frame_side_data, static_params
            import json
            ffprobe = shutil.which("ffprobe")
            if not ffprobe:
                raise EncodeError("Missing ffprobe")
            path = request.path.expanduser().resolve()
            info = probe(path, ffprobe)
            videos = streams(info, "video")
            if not videos:
                raise EncodeError("No video stream")
            video = videos[0]
            sides = list(video.get("side_data_list", [])) + frame_side_data(path, ffprobe)
            print(json.dumps({"path": str(path), "video": video, "hdr": classify(video, sides),
                              "color_params": static_params(video, sides), "audio": streams(info, "audio")}, indent=2))
            return 0
        plan = plan_request(request)
    except KeyboardInterrupt:
        print("\nInput planning interrupted.", file=sys.stderr)
        return 130
    except (EncodeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return run_plan(plan)
