"""Immutable requests, resolved jobs, options, and outcomes."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, TypedDict


class EncodeError(Exception):
    """An actionable validation, dependency, encode, or verification error."""


@dataclass(frozen=True)
class CrfQuality:
    value: Decimal

    def __post_init__(self) -> None:
        if not self.value.is_finite():
            raise EncodeError("Quality must be finite")


@dataclass(frozen=True)
class TargetBitrate:
    kbps: int

    def __post_init__(self) -> None:
        if type(self.kbps) is not int or self.kbps <= 0:
            raise EncodeError("Video bitrate must be a positive integer in kbps")


@dataclass(frozen=True)
class VideoOptions:
    encoder: str = "svt-av1"
    speed: int = 6
    rate: CrfQuality | TargetBitrate | None = None
    pix_format: str = "yuv420p10le"
    film_grain: int = 0
    film_grain_denoise: int = 0
    disable_temporal_filtering: bool = False
    tune: int | None = None
    temporal_filtering: str = "auto"
    encoder_params: tuple[tuple[str, str], ...] = ()
    hdr_mode: str = "auto"
    color_params: tuple[tuple[str, str], ...] = ()
    crop: str | None = None
    dolby_vision_rpu: str | None = None
    hdr10plus_json: str | None = None


@dataclass(frozen=True)
class AudioOptions:
    mode: str = "copy"
    bitrate_bps: int | None = None
    tracks: tuple[int, ...] | None = None
    remap_surround: bool = False
    track_modes: tuple[tuple[int, str, int | None], ...] = ()


@dataclass(frozen=True)
class ExecutionOptions:
    workers: int = 0
    threads: int = 2
    chunk_method: str | None = None
    concat: str = "auto"
    split_method: str | None = None
    extra_split: int | None = None
    scenes: Path | None = None


@dataclass(frozen=True)
class PublishOptions:
    dry_run: bool = False
    overwrite: bool = False
    keep_temp: bool = False


@dataclass(frozen=True)
class VmafOptions:
    threads: str | int = "auto"
    log: Path | None = None
    grain_provenance: tuple[int, int] | None = None
    model: Path | None = None
    hdr: bool = False
    features: tuple[str, ...] = ()
    crop: str | None = None


@dataclass(frozen=True)
class InputSpec:
    path: Path
    require_directory: bool = False


@dataclass(frozen=True)
class OutputSpec:
    path: Path
    directory: bool | None = None  # None preserves legacy inference.
    format: str | None = None
    suffix: str | None = None


@dataclass(frozen=True)
class BatchOptions:
    recursive: bool = False
    fail_fast: bool = False


@dataclass(frozen=True)
class EncodeRequest:
    source: InputSpec
    destination: OutputSpec
    video: VideoOptions
    audio: AudioOptions = field(default_factory=AudioOptions)
    execution: ExecutionOptions = field(default_factory=ExecutionOptions)
    publication: PublishOptions = field(default_factory=PublishOptions)
    analysis: VmafOptions | None = None
    batch: BatchOptions = field(default_factory=BatchOptions)

    def __post_init__(self) -> None:
        if self.video.rate is None:
            raise EncodeError("Encoding requires --crf or --video-bitrate")


@dataclass(frozen=True)
class VmafRequest:
    reference: Path
    distorted: Path
    analysis: VmafOptions = field(default_factory=VmafOptions)
    publication: PublishOptions = field(default_factory=PublishOptions)
    execution: ExecutionOptions = field(default_factory=ExecutionOptions)
    batch: BatchOptions = field(default_factory=BatchOptions)
    container_hint: str | None = None  # Optional extension constraint from legacy syntax.


@dataclass(frozen=True)
class RecoverySettings:
    source: Path
    destination: OutputSpec
    audio: AudioOptions
    reference: Path | None = None
    batch: BatchOptions = field(default_factory=BatchOptions)
    video: VideoOptions = field(default_factory=VideoOptions)


@dataclass(frozen=True)
class ResumeRequest:
    workdir: Path
    publication: PublishOptions = field(default_factory=PublishOptions)
    analysis: VmafOptions | None = None
    output: Path | None = None
    concat: str | None = None
    settings: EncodeRequest | None = None
    reference: Path | None = None


@dataclass(frozen=True)
class RecoverRequest:
    workdir: Path
    publication: PublishOptions = field(default_factory=PublishOptions)
    analysis: VmafOptions | None = None
    output: Path | None = None
    settings: RecoverySettings | None = None


Request = EncodeRequest | VmafRequest | ResumeRequest | RecoverRequest


@dataclass(frozen=True)
class Config:
    """Resolved per-file job. Projections keep media algorithms easy to audit."""
    input: Path
    output: Path
    video_options: VideoOptions = field(default_factory=VideoOptions)
    audio_options: AudioOptions = field(default_factory=AudioOptions)
    execution: ExecutionOptions = field(default_factory=ExecutionOptions)
    publication: PublishOptions = field(default_factory=PublishOptions)
    analysis: VmafOptions | None = None
    operation: Literal["encode", "vmaf", "resume", "recover"] = "encode"
    retained_workdir: Path | None = None
    reference_input: Path | None = None

    def __post_init__(self) -> None:
        if self.operation in {"encode", "resume"} and self.video_options.rate is None:
            raise EncodeError("Encoding requires --crf or --video-bitrate")
        if self.operation in {"resume", "recover"} and self.retained_workdir is None:
            raise EncodeError("Reuse requires a retained working directory")
        if self.operation == "vmaf" and self.analysis is None:
            raise EncodeError("VMAF analysis settings are required")

    @property
    def mode(self) -> str:
        return "vbr" if isinstance(self.video_options.rate, TargetBitrate) else "crf"

    @property
    def crf(self) -> Decimal | None:
        rate = self.video_options.rate
        return rate.value if isinstance(rate, CrfQuality) else None

    @property
    def video_bitrate(self) -> int | None:
        rate = self.video_options.rate
        return rate.kbps if isinstance(rate, TargetBitrate) else None

    @property
    def vmaf(self) -> bool:
        return self.analysis is not None

    @property
    def vmaf_only(self) -> bool:
        return self.operation == "vmaf"

    @property
    def recover_workdir(self) -> Path | None:
        return self.retained_workdir if self.operation == "recover" else None

    @property
    def resume_workdir(self) -> Path | None:
        return self.retained_workdir if self.operation == "resume" else None

    @property
    def encoder(self) -> str:
        return self.video_options.encoder

    @property
    def speed(self) -> int:
        return self.video_options.speed

    @property
    def pix_format(self) -> str:
        return self.video_options.pix_format

    @property
    def film_grain(self) -> int:
        return self.video_options.film_grain

    @property
    def film_grain_denoise(self) -> int:
        return self.video_options.film_grain_denoise

    @property
    def disable_temporal_filtering(self) -> bool:
        return self.video_options.disable_temporal_filtering

    @property
    def audio(self) -> str:
        return self.audio_options.mode

    @property
    def audio_bitrate(self) -> int | None:
        return self.audio_options.bitrate_bps

    @property
    def audio_tracks(self) -> tuple[int, ...] | None:
        return self.audio_options.tracks

    @property
    def opus_remap_surround(self) -> bool:
        return self.audio_options.remap_surround

    @property
    def workers(self) -> int:
        return self.execution.workers

    @property
    def threads(self) -> int:
        return self.execution.threads

    @property
    def chunk_method(self) -> str | None:
        return self.execution.chunk_method

    @property
    def concat(self) -> str:
        return self.execution.concat

    @property
    def dry_run(self) -> bool:
        return self.publication.dry_run

    @property
    def overwrite(self) -> bool:
        return self.publication.overwrite

    @property
    def keep_temp(self) -> bool:
        return self.publication.keep_temp

    @property
    def vmaf_threads(self) -> str | int:
        return self.analysis.threads if self.analysis else "auto"

    @property
    def vmaf_log(self) -> Path | None:
        return self.analysis.log if self.analysis else None


def replace_config(config: Config, **updates: Any) -> Config:
    """Derive a job without mutating its grouped options or original reference."""
    grouped: dict[str, dict[str, Any]] = {}
    projections = {'disable_temporal_filtering': ('video_options', 'disable_temporal_filtering'), 'encoder': ('video_options', 'encoder'), 'speed': ('video_options', 'speed'), 'pix_format': ('video_options', 'pix_format'), 'film_grain': ('video_options', 'film_grain'), 'film_grain_denoise': ('video_options', 'film_grain_denoise'), 'audio': ('audio_options', 'mode'), 'audio_bitrate': ('audio_options', 'bitrate_bps'), 'audio_tracks': ('audio_options', 'tracks'), 'opus_remap_surround': ('audio_options', 'remap_surround'), 'workers': ('execution', 'workers'), 'threads': ('execution', 'threads'), 'chunk_method': ('execution', 'chunk_method'), 'concat': ('execution', 'concat'), 'dry_run': ('publication', 'dry_run'), 'overwrite': ('publication', 'overwrite'), 'keep_temp': ('publication', 'keep_temp')}
    direct = {}
    for name, value in updates.items():
        if name in projections:
            group, member = projections[name]
            grouped.setdefault(group, {})[member] = value
        elif name == "crf":
            grouped.setdefault("video_options", {})["rate"] = CrfQuality(value) if value is not None else None
        elif name == "video_bitrate":
            grouped.setdefault("video_options", {})["rate"] = TargetBitrate(value) if value is not None else None
        elif name in {"vmaf_threads", "vmaf_log"}:
            grouped.setdefault("analysis", {})[{"vmaf_threads": "threads", "vmaf_log": "log"}[name]] = value
        elif name in {"recover_workdir", "resume_workdir"}:
            direct["operation"] = "recover" if name == "recover_workdir" else "resume"
            direct["retained_workdir"] = value
        else:
            direct[name] = value
    for group, values in grouped.items():
        original = getattr(config, group)
        direct[group] = replace(original if original is not None else VmafOptions(), **values)
    return replace(config, **direct)


class ProbeInfo(TypedDict, total=False):
    streams: list[dict[str, Any]]
    format: dict[str, Any]
    chapters: list[dict[str, Any]]


@dataclass(frozen=True)
class EncodeJob:
    original: Config
    reference_info: ProbeInfo
    prepared: Config
    prepared_info: ProbeInfo
    audio_mapping: tuple[int, ...]


@dataclass(frozen=True)
class JobResult:
    exit_code: int
    output: Path
    workdir: Path | None = None
    failure_stage: str | None = None
    media_published: bool = False


@dataclass(frozen=True)
class JobPlan:
    jobs: tuple[Config, ...]
    batch: bool = False
    fail_fast: bool = False
    dry_run: bool = False
