"""Encoders for av1an helper."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from decimal import Decimal, InvalidOperation
import re
from .hdr import HDR_MODES, validate_color_params
from .preprocessing import crop_values
from .media import audio_params
from .models import Config, CrfQuality, EncodeError, TargetBitrate, VideoOptions


def grain_params(config: Config) -> list[str]:
    if not config.film_grain:
        return []
    if config.encoder in {"svt-av1", "svt-av1-hdr"}:
        return ["--film-grain", str(config.film_grain), "--film-grain-denoise", str(config.film_grain_denoise)]
    return [f"--denoise-noise-level={config.film_grain}", f"--enable-dnl-denoising={config.film_grain_denoise}"]


# Curated SVT controls; additional versions are checked against EncApp help.
# Rate/preset/paths and other helper-managed settings cannot be overridden.
SVT_TUNING = {
    "variance-boost-curve": (0, 3), "variance-boost-strength": (1, 4),
    "variance-octile": (1, 8), "enable-variance-boost": (0, 1),
    "ac-bias": (0, 8), "tx-bias": (0, 3), "tf-strength": (0, 4),
    "kf-tf-strength": (0, 4), "qp-scale-compress-strength": (0, 8),
    "luminance-qp-bias": (0, 100), "cdef-scaling": (1, 30),
    "noise": (0, 200), "noise-chroma": (-1, 200), "noise-size": (-1, 13),
    "noise-chroma-from-luma": (0, 1), "noise-norm-strength": (0, 4),
    "noise-adaptive-filtering": (0, 4), "hbd-mds": (-1, 2),
    "enable-qm": (0, 1), "qm-min": (0, 15), "qm-max": (0, 15),
    "chroma-qm-min": (0, 15), "chroma-qm-max": (0, 15),
    "sharpness": (0, 7), "enable-restoration": (0, 1), "enable-cdef": (0, 1),
    "enable-alt-cdef": (0, 4), "enable-qmpsnr": (0, 1),
    "sharp-tx": (0, 1),
}
FLOAT_TUNING = {"ac-bias", "qp-scale-compress-strength"}

def validate_tuning(params):
    seen = set()
    for key, value in params:
        if not isinstance(key, str) or key not in SVT_TUNING or key in seen:
            raise EncodeError(f"Unsupported, duplicate, or helper-managed encoder parameter: {key}")
        seen.add(key)
        low, high = SVT_TUNING[key]
        try:
            d = Decimal(value)
            if not d.is_finite() or not low <= d <= high or (key not in FLOAT_TUNING and d != d.to_integral_value()):
                raise ValueError
            if not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
                raise ValueError
        except (InvalidOperation, ValueError, TypeError):
            raise EncodeError(f"Encoder parameter {key} must be {'numeric' if key in FLOAT_TUNING else 'an integer'} in {low}..{high}")

def video_params(config: Config) -> list[str]:
    opts = config.video_options
    if config.encoder in {"svt-av1", "svt-av1-hdr"}:
        result = ["--preset", str(config.speed), "--lp", str(config.threads), "--scd", "0", "--irefresh-type", "2"]
        if opts.tune is not None:
            result += ["--tune", str(opts.tune)]
        if config.disable_temporal_filtering or opts.temporal_filtering == "off":
            result += ["--enable-tf", "0", "--enable-kf-tf", "0"]
        elif opts.temporal_filtering == "on":
            result += ["--enable-tf", "1", "--enable-kf-tf", "1"]
        if config.mode == "crf":
            result += ["--rc", "0", "--crf", format(config.crf, "f"), "--keyint", "-1"]
        else:
            result += ["--rc", "1", "--tbr", str(config.video_bitrate)]
        result += grain_params(config)
        for key, value in (*opts.encoder_params, *opts.color_params):
            result += ["--" + key, value]
        if opts.dolby_vision_rpu:
            result += ["--dolby-vision-rpu", opts.dolby_vision_rpu]
        if opts.hdr10plus_json:
            result += ["--hdr10plus-json", opts.hdr10plus_json]
        return result
    result = ["--good", f"--cpu-used={config.speed}", f"--threads={config.threads}", "--row-mt=1"]
    if config.mode == "crf":
        return result + ["--end-usage=q", f"--cq-level={config.crf:.0f}", "--disable-kf", "--kf-max-dist=9999"] + grain_params(config)
    return result + ["--end-usage=vbr", f"--target-bitrate={config.video_bitrate}"] + grain_params(config)


def build_command(config: Config, info: dict[str, Any], tools: dict[str, str], work: Path) -> list[str]:
    concat = config.concat if config.concat != "auto" else (
        "mkvmerge" if config.output.suffix.lower() == ".mkv" and "mkvmerge" in tools else "ffmpeg")
    cache = config.resume_workdir / "av1an" if config.resume_workdir else work / "av1an"
    command = [tools["av1an"], "-i", str(config.input), "-o", str(work / ("encoded" + config.output.suffix.lower())),
               "--encoder", "svt-av1" if config.encoder in {"svt-av1", "svt-av1-hdr"} else "aom",
               "--passes", "1" if config.mode == "crf" else "2", "--no-defaults",
               "--video-params=" + " ".join(video_params(config)),
               "--audio-params=" + " ".join(audio_params(config, info)),
               "--workers", str(config.workers), "--pix-format", config.pix_format,
               "--concat", concat, "--temp", str(cache),
               "--cache-mode", "temp", "--log-file", str(work / "av1an.log"), "--keep", "-n"]
    if config.video_options.crop:
        command += ["-f", "-vf crop=" + config.video_options.crop]
    execution = config.execution
    if execution.split_method:
        command += ["--split-method", execution.split_method]
    if execution.extra_split is not None:
        command += ["--extra-split", str(execution.extra_split)]
    if execution.scenes:
        command += ["--scenes", str(execution.scenes)]
    if config.chunk_method:
        command += ["--chunk-method", config.chunk_method]
    if config.resume_workdir:
        command.append("--resume")
    return command



def validate_video(video: VideoOptions, require_rate: bool = True) -> None:
    """Validate shared encoder semantics independently of the CLI spelling."""
    if video.encoder not in {"svt-av1", "svt-av1-hdr", "libaom"}:
        raise EncodeError("Encoder must be svt-av1, svt-av1-hdr or libaom")
    if type(video.disable_temporal_filtering) is not bool:
        raise EncodeError("Invalid temporal filtering setting: expected boolean")
    if video.disable_temporal_filtering and video.encoder not in {"svt-av1", "svt-av1-hdr"}:
        raise EncodeError("--disable-temporal-filtering requires --encoder svt-av1")
    if video.tune is not None and (type(video.tune) is not int or not 0 <= video.tune <= 6):
        raise EncodeError("--tune must be an integer in 0..6; availability depends on the installed build")
    if video.temporal_filtering not in {"auto", "off", "on"} or video.disable_temporal_filtering and video.temporal_filtering == "on":
        raise EncodeError("Invalid or conflicting temporal filtering setting")
    if video.encoder == "libaom" and (video.tune is not None or video.temporal_filtering != "auto" or video.encoder_params or video.color_params):
        raise EncodeError("These tuning/color options require an SVT encoder")
    validate_tuning(video.encoder_params)
    validate_color_params(video.color_params)
    if video.hdr_mode not in HDR_MODES:
        raise EncodeError("Unknown HDR mode")
    if video.dolby_vision_rpu and video.hdr10plus_json:
        raise EncodeError("Choose either Dolby Vision or HDR10+ metadata, not both")
    for path in (video.dolby_vision_rpu, video.hdr10plus_json):
        if path is not None and (not isinstance(path, str) or not path or any(c in path for c in ("\n", "\r", "\0"))):
            raise EncodeError("Invalid dynamic HDR metadata path")
    if video.crop not in (None, "auto"):
        crop_values(video.crop)
    params = dict(video.encoder_params)
    if video.film_grain and Decimal(params.get("noise", "0")) > 0:
        raise EncodeError("Choose native film grain or generated --noise, not both")
    max_speed = 13 if video.encoder in {"svt-av1", "svt-av1-hdr"} else 6
    if type(video.speed) is not int or not (-3 if video.encoder == "svt-av1-hdr" else 0) <= video.speed <= max_speed:
        raise EncodeError(f"--speed for {video.encoder} must be between {(-3 if video.encoder == 'svt-av1-hdr' else 0)} and {max_speed}")
    if type(video.film_grain) is not int or not 0 <= video.film_grain <= 50:
        raise EncodeError("--film-grain must be an integer between 0 and 50")
    if video.film_grain_denoise not in (0, 1):
        raise EncodeError("Grain denoise must be 0 or 1")
    if video.film_grain_denoise and not video.film_grain:
        raise EncodeError("--film-grain-denoise 1 requires positive --film-grain")
    if video.pix_format not in {"yuv420p", "yuv420p10le"}:
        raise EncodeError("Pixel format must be yuv420p or yuv420p10le")
    rate = video.rate
    if require_rate and rate is None:
        raise EncodeError("Encoding requires --crf or --video-bitrate")
    if isinstance(rate, CrfQuality):
        quality = rate.value
        if video.encoder in {"svt-av1", "svt-av1-hdr"}:
            if not 1 <= quality <= 70 or quality * 4 != (quality * 4).to_integral_value():
                raise EncodeError("SVT --crf must be 1..70 in 0.25 increments")
        elif not 0 <= quality <= 63 or quality != quality.to_integral_value():
            raise EncodeError("libaom --crf must be an integer between 0 and 63")
    elif isinstance(rate, TargetBitrate) and video.encoder in {"svt-av1", "svt-av1-hdr"} and rate.kbps > 100_000:
        raise EncodeError("SVT --video-bitrate must not exceed 100000 kbps")
