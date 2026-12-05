"""Encoders for av1an helper."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from .media import audio_params
from .models import Config, CrfQuality, EncodeError, TargetBitrate, VideoOptions


def grain_params(config: Config) -> list[str]:
    if not config.film_grain:
        return []
    if config.encoder == "svt-av1":
        return ["--film-grain", str(config.film_grain), "--film-grain-denoise", str(config.film_grain_denoise)]
    return [f"--denoise-noise-level={config.film_grain}", f"--enable-dnl-denoising={config.film_grain_denoise}"]


def video_params(config: Config) -> list[str]:
    if config.encoder == "svt-av1":
        result = ["--preset", str(config.speed), "--lp", str(config.threads), "--scd", "0", "--irefresh-type", "2"]
        if config.disable_temporal_filtering:
            result += ["--enable-tf", "0", "--enable-kf-tf", "0"]
        if config.mode == "crf":
            return result + ["--rc", "0", "--crf", format(config.crf, "f"), "--keyint", "-1"] + grain_params(config)
        # A finite closed GOP is required for SVT VBR; no inherited CRF/keyint=0 defaults.
        return result + ["--rc", "1", "--tbr", str(config.video_bitrate)] + grain_params(config)
    result = ["--good", f"--cpu-used={config.speed}", f"--threads={config.threads}", "--row-mt=1"]
    if config.mode == "crf":
        return result + ["--end-usage=q", f"--cq-level={config.crf:.0f}", "--disable-kf", "--kf-max-dist=9999"] + grain_params(config)
    return result + ["--end-usage=vbr", f"--target-bitrate={config.video_bitrate}"] + grain_params(config)


def build_command(config: Config, info: dict[str, Any], tools: dict[str, str], work: Path) -> list[str]:
    concat = config.concat if config.concat != "auto" else (
        "mkvmerge" if config.output.suffix.lower() == ".mkv" and "mkvmerge" in tools else "ffmpeg")
    cache = config.resume_workdir / "av1an" if config.resume_workdir else work / "av1an"
    command = [tools["av1an"], "-i", str(config.input), "-o", str(work / ("encoded" + config.output.suffix.lower())),
               "--encoder", "svt-av1" if config.encoder == "svt-av1" else "aom",
               "--passes", "1" if config.mode == "crf" else "2", "--no-defaults",
               "--video-params=" + " ".join(video_params(config)),
               "--audio-params=" + " ".join(audio_params(config, info)),
               "--workers", str(config.workers), "--pix-format", config.pix_format,
               "--concat", concat, "--temp", str(cache),
               "--cache-mode", "temp", "--log-file", str(work / "av1an.log"), "--keep", "-n"]
    if config.chunk_method:
        command += ["--chunk-method", config.chunk_method]
    if config.resume_workdir:
        command.append("--resume")
    return command



def validate_video(video: VideoOptions, require_rate: bool = True) -> None:
    """Validate shared encoder semantics independently of the CLI spelling."""
    if video.encoder not in {"svt-av1", "libaom"}:
        raise EncodeError("Encoder must be svt-av1 or libaom")
    if type(video.disable_temporal_filtering) is not bool:
        raise EncodeError("Invalid temporal filtering setting: expected boolean")
    if video.disable_temporal_filtering and video.encoder != "svt-av1":
        raise EncodeError("--disable-temporal-filtering requires --encoder svt-av1")
    max_speed = 13 if video.encoder == "svt-av1" else 6
    if type(video.speed) is not int or not 0 <= video.speed <= max_speed:
        raise EncodeError(f"--speed for {video.encoder} must be between 0 and {max_speed}")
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
        if video.encoder == "svt-av1":
            if not 1 <= quality <= 70 or quality * 4 != (quality * 4).to_integral_value():
                raise EncodeError("SVT --crf must be 1..70 in 0.25 increments")
        elif not 0 <= quality <= 63 or quality != quality.to_integral_value():
            raise EncodeError("libaom --crf must be an integer between 0 and 63")
    elif isinstance(rate, TargetBitrate) and video.encoder == "svt-av1" and rate.kbps > 100_000:
        raise EncodeError("SVT --video-bitrate must not exceed 100000 kbps")
