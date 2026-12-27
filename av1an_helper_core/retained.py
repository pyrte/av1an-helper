"""Retained for av1an helper."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shlex
from typing import Any
from .encoders import video_params
from .media import probe, selected_audio, verify_audio
from .models import Config, EncodeError


def check_resume(config: Config, info: dict[str, Any], ffprobe: str) -> int:
    """Refuse a resume that av1an could silently restart as a fresh encode."""
    cache = config.resume_workdir / "av1an"
    try:
        chunks = json.loads((cache / "chunks.json").read_text(encoding="utf-8"))
        done = json.loads((cache / "done.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EncodeError(f"Cannot safely resume: readable chunks.json and done.json are required in {cache}: {exc}") from exc
    if not isinstance(chunks, list) or not chunks or not isinstance(done, dict) or not isinstance(done.get("done"), dict):
        raise EncodeError("Cannot safely resume: invalid or empty av1an chunk state")
    if config.video_options.hdr_mode in {"dolby-vision", "hdr10plus"} and len(chunks) != 1:
        raise EncodeError("Dynamic HDR resume requires exactly one saved chunk")
    expected_encoder = "svt_av1" if config.encoder in {"svt-av1", "svt-av1-hdr"} else "aom"
    expected_passes = 1 if config.mode == "crf" else 2
    names = set()
    frame_total = 0
    for chunk in chunks:
        if not isinstance(chunk, dict) or type(chunk.get("index")) is not int or chunk["index"] < 0:
            raise EncodeError("Cannot safely resume: invalid chunk index")
        name = f"{chunk['index']:05d}"
        if name in names:
            raise EncodeError("Cannot safely resume: duplicate chunk index")
        names.add(name)
        if (chunk.get("encoder") != expected_encoder or chunk.get("passes") != expected_passes
                or chunk.get("video_params") != video_params(config)):
            raise EncodeError("Resume video settings differ from the saved chunks; use the original "
                              "--encoder, --speed, --mode, --crf/--video-bitrate, --threads, "
                              "--film-grain, --film-grain-denoise, and --disable-temporal-filtering")
        saved_temp = chunk.get("temp")
        if not isinstance(saved_temp, str) or Path(saved_temp).resolve() != cache:
            raise EncodeError("Saved chunks refer to a different cache path; keep the working directory at its original location")
        record = done["done"].get(name)
        if not isinstance(record, dict) or type(record.get("frames")) is not int or record["frames"] <= 0:
            raise EncodeError(f"Chunk {name} is not marked complete. --resume-workdir retries concatenation only after all chunks finish")
        extension = chunk.get("output_ext", "")
        if not isinstance(extension, str) or not re.fullmatch(r"[A-Za-z0-9]+", extension):
            raise EncodeError("Cannot safely resume: invalid chunk file extension")
        encoded = cache / "encode" / (name + "." + extension)
        if not encoded.is_file() or encoded.stat().st_size == 0:
            raise EncodeError(f"Completed chunk file is missing or empty: {encoded}")
        if type(record.get("size_bytes")) is int and record["size_bytes"] != encoded.stat().st_size:
            raise EncodeError(f"Completed chunk file size changed: {encoded}")
        frame_total += record["frames"]
    if set(done["done"]) != names or done.get("frames") != frame_total:
        raise EncodeError("Cannot safely resume: completed chunk/frame counts do not match the saved queue")
    if done.get("audio_done") is not True:
        raise EncodeError("Cannot safely resume: the auxiliary-track encode is not marked complete")
    if selected_audio(info, config):
        audio = cache / "audio.mkv"
        if not audio.is_file():
            raise EncodeError(f"Retained encoded audio is missing: {audio}")
        verify_audio(info, probe(audio, ffprobe), config)
    return len(chunks)



MANIFEST_NAME = "helper-state.json"
MANIFEST_VERSION = 1
STAGES = {"created", "preflight", "prepared", "encoding", "assembled", "verified",
          "published", "complete", "failed", "interrupted"}


def file_identity(path: Path) -> dict:
    resolved = path.resolve()
    stat = resolved.stat()
    return {"path": str(resolved), "device": stat.st_dev, "inode": stat.st_ino,
            "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def probe_signature(info: dict) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(info, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def serialize_config(config: Config) -> dict:
    from .models import CrfQuality, TargetBitrate
    video, audio, execution = config.video_options, config.audio_options, config.execution
    rate = video.rate
    if isinstance(rate, CrfQuality):
        saved_rate = {"kind": "crf", "value": str(rate.value)}
    elif isinstance(rate, TargetBitrate):
        saved_rate = {"kind": "vbr", "kbps": rate.kbps}
    else:
        raise EncodeError("Only an encoding job can create a reusable manifest")
    return {
        "input": str(config.input), "output": str(config.output),
        "video": {"encoder": video.encoder, "speed": video.speed, "rate": saved_rate,
                  "pix_format": video.pix_format, "film_grain": video.film_grain,
                  "film_grain_denoise": video.film_grain_denoise,
                  "disable_temporal_filtering": video.disable_temporal_filtering,
                  "tune": video.tune, "temporal_filtering": video.temporal_filtering,
                  "encoder_params": list(map(list, video.encoder_params)), "hdr_mode": video.hdr_mode,
                  "color_params": list(map(list, video.color_params)), "crop": video.crop,
                  "dolby_vision_rpu": video.dolby_vision_rpu, "hdr10plus_json": video.hdr10plus_json},
        "audio": {"mode": audio.mode, "bitrate_bps": audio.bitrate_bps,
                  "tracks": list(audio.tracks) if audio.tracks is not None else None,
                  "remap_surround": audio.remap_surround, "track_modes": list(map(list, audio.track_modes))},
        "execution": {"workers": execution.workers, "threads": execution.threads,
                      "chunk_method": execution.chunk_method, "concat": execution.concat,
                      "split_method": execution.split_method, "extra_split": execution.extra_split,
                      "scenes": str(execution.scenes) if execution.scenes else None},
        "encoder_params": video_params(config),
    }


def deserialize_config(data: dict) -> Config:
    """Validate typed manifest settings before constructing an executable job."""
    from decimal import Decimal, InvalidOperation
    from .encoders import validate_video
    from .models import AudioOptions, CrfQuality, ExecutionOptions, TargetBitrate, VideoOptions
    def number(value, name, minimum=0):
        if type(value) is not int or value < minimum:
            raise EncodeError(f"Invalid manifest {name}: expected integer >= {minimum}")
        return value
    def path(value, name):
        if not isinstance(value, str) or not value or not Path(value).is_absolute():
            raise EncodeError(f"Invalid manifest {name}: expected an absolute path")
        return Path(value)
    try:
        video, audio, execution = data["video"], data["audio"], data["execution"]
        rate_data = video["rate"]
        if rate_data["kind"] == "crf" and isinstance(rate_data["value"], str):
            rate = CrfQuality(Decimal(rate_data["value"]))
        elif rate_data["kind"] == "vbr":
            rate = TargetBitrate(number(rate_data["kbps"], "bitrate", 1))
        else:
            raise EncodeError("Invalid manifest rate control")
        video_options = VideoOptions(video["encoder"], number(video["speed"], "speed", -3), rate,
                                     video["pix_format"], number(video["film_grain"], "grain"),
                                     number(video["film_grain_denoise"], "denoise"),
                                     video.get("disable_temporal_filtering", False), tune=video.get("tune"),
                                     temporal_filtering=video.get("temporal_filtering", "auto"),
                                     encoder_params=tuple(tuple(x) for x in video.get("encoder_params", [])),
                                     hdr_mode=video.get("hdr_mode", "auto"), color_params=tuple(tuple(x) for x in video.get("color_params", [])),
                                     crop=video.get("crop"), dolby_vision_rpu=video.get("dolby_vision_rpu"), hdr10plus_json=video.get("hdr10plus_json"))
        validate_video(video_options)
        tracks = audio["tracks"]
        if tracks is not None:
            if not isinstance(tracks, list) or any(type(value) is not int or value < 0 for value in tracks) or len(set(tracks)) != len(tracks):
                raise EncodeError("Invalid manifest audio selection")
            tracks = tuple(tracks)
        bitrate = audio["bitrate_bps"]
        if bitrate is not None:
            number(bitrate, "audio bitrate", 1)
        if audio["mode"] not in {"copy", "opus"} or type(audio["remap_surround"]) is not bool:
            raise EncodeError("Invalid manifest audio settings")
        if audio["mode"] == "copy" and (bitrate is not None or audio["remap_surround"]):
            raise EncodeError("Invalid manifest Opus settings for copied audio")
        audio_options = AudioOptions(audio["mode"], bitrate, tracks, audio["remap_surround"], tuple(tuple(x) for x in audio.get("track_modes", [])))
        workers = number(execution["workers"], "workers")
        threads = number(execution["threads"], "threads", 1)
        if threads > 64 or execution["concat"] not in {"auto", "mkvmerge", "ffmpeg"} or execution["chunk_method"] not in {
                None, "hybrid", "select", "segment", "bestsource", "lsmash", "ffms2", "dgdecnv"}:
            raise EncodeError("Invalid manifest execution settings")
        result = Config(path(data["input"], "input"), path(data["output"], "output"), video_options, audio_options,
                        ExecutionOptions(workers, threads, execution["chunk_method"], execution["concat"],
                                         execution.get("split_method"), execution.get("extra_split"),
                                         path(execution["scenes"], "scenes") if execution.get("scenes") else None))
        from .planning import validate_options
        validate_options(result.video_options, result.audio_options, result.execution)
        if data["encoder_params"] != video_params(result):
            raise EncodeError("Manifest encoder parameters disagree with its saved settings")
        return result
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError, AttributeError) as exc:
        raise EncodeError(f"Invalid manifest settings: {exc}") from exc


def begin_state(work: Path, config: Config, info: dict, tools: dict[str, str]) -> None:
    from .media import selected_audio
    from .storage import atomic_json
    executable_identities = {}
    for name, value in tools.items():
        if name != "grain_build" and Path(value).is_file():
            executable_identities[name] = file_identity(Path(value))
    data = {"schema_version": MANIFEST_VERSION, "workdir": str(work.resolve()), "stage": "created",
            "original": serialize_config(config), "source_identity": file_identity(config.input),
            "source_probe_signature": probe_signature(info), "prepared": None,
            "audio_mapping": [index for index, _ in selected_audio(info, config)],
            "cache_path": str(work / "av1an"), "tools": executable_identities,
            "grain_build": tools.get("grain_build"),
            "dynamic_metadata": {value: file_identity(Path(value)) for value in
                                 (config.video_options.dolby_vision_rpu, config.video_options.hdr10plus_json)
                                 if value and value != "auto"}}
    atomic_json(work / MANIFEST_NAME, data)


def read_state(work: Path) -> dict:
    try:
        data = json.loads((work / MANIFEST_NAME).read_text(encoding="utf-8"),
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError("nonfinite number")))
    except (OSError, ValueError) as exc:
        raise EncodeError(f"Cannot read reusable manifest {work / MANIFEST_NAME}: {exc}") from exc
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != MANIFEST_VERSION:
        raise EncodeError("Unsupported or invalid helper-state.json schema version")
    if not isinstance(data.get("stage"), str) or data["stage"] not in STAGES:
        raise EncodeError("Invalid manifest lifecycle stage")
    return data


def prepare_state(work: Path, config: Config, info: dict) -> None:
    from .storage import atomic_json
    data = read_state(work)
    data.update(stage="prepared", prepared=serialize_config(config), prepared_identity=file_identity(config.input),
                prepared_probe_signature=probe_signature(info))
    atomic_json(work / MANIFEST_NAME, data)


def set_stage(work: Path, stage: str) -> None:
    from .storage import atomic_json
    if (work / MANIFEST_NAME).is_file():
        data = read_state(work)
        data["stage"] = stage
        atomic_json(work / MANIFEST_NAME, data)


def resolve_reuse(request):
    """Load trusted-by-validation settings; cached media remains independently checked."""
    from dataclasses import replace
    import shutil
    from .media import selected_audio
    from .models import EncodeRequest, InputSpec, OutputSpec, RecoverySettings, ResumeRequest
    work = request.workdir.expanduser().resolve()
    legacy_flag = "--resume-workdir" if isinstance(request, ResumeRequest) else "--recover-workdir"
    fallback = (f"For an older workdir, use: av1an_helper.py -i ORIGINAL_OR_SELECTED_INPUT -o OUTPUT "
                f"{legacy_flag} {shlex.quote(str(work))} --audio PREVIOUS_MODE "
                "[previous audio options]" + (" --encoder PREVIOUS_ENCODER --speed PREVIOUS_SPEED "
                "--mode PREVIOUS_MODE [--crf PREVIOUS_QUALITY | --video-bitrate PREVIOUS_KBPS] "
                "[previous video/resource options]"
                if isinstance(request, ResumeRequest) else ""))
    try:
        data = read_state(work)
        if data.get("workdir") != str(work) or data.get("cache_path") != str(work / "av1an"):
            raise EncodeError("Manifest/cache refers to a different working directory; keep it at its original location")
        original = deserialize_config(data["original"])
        for value in (original.video_options.dolby_vision_rpu, original.video_options.hdr10plus_json):
            if value and (value == "auto" or file_identity(Path(value)) != data.get("dynamic_metadata", {}).get(value)):
                raise EncodeError("Retained dynamic HDR metadata changed or is missing")
        if data.get("prepared") is None:
            raise EncodeError("Input preparation did not complete; no prepared input can be reused")
        prepared = deserialize_config(data["prepared"])
        if prepared.output != original.output or prepared.video_options != original.video_options or prepared.execution != original.execution:
            raise EncodeError("Prepared settings disagree with the original run")
        expected_audio = replace(original.audio_options, tracks=None)
        if prepared.audio_options != expected_audio:
            raise EncodeError("Prepared audio settings disagree with the original selection")
        expected_input = work / "selected-input.mkv" if original.audio_tracks is not None else original.input
        if prepared.input != expected_input:
            raise EncodeError("Prepared input does not match the saved selection")
        if request.output is not None and request.output.suffix.lower() != original.output.suffix.lower():
            raise EncodeError("Reuse output must keep the saved container extension")
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            raise EncodeError("Missing executables on PATH: ffprobe")
        for config, identity_key, signature_key in ((original, "source_identity", "source_probe_signature"),
                                                    (prepared, "prepared_identity", "prepared_probe_signature")):
            if file_identity(config.input) != data[identity_key]:
                raise EncodeError(f"Source file identity changed since the saved run: {config.input}")
            info = probe(config.input, ffprobe)
            if probe_signature(info) != data[signature_key]:
                raise EncodeError(f"Source probe changed since the saved run: {config.input}")
            if identity_key == "source_identity" and data.get("audio_mapping") != [index for index, _ in selected_audio(info, original)]:
                raise EncodeError("Manifest audio mapping disagrees with its saved selection")
        analysis = request.analysis
        if analysis is not None:
            analysis = replace(analysis, grain_provenance=(original.film_grain, original.film_grain_denoise), crop=original.video_options.crop)
        destination = OutputSpec(original.output, directory=False)
        if isinstance(request, ResumeRequest):
            settings = EncodeRequest(InputSpec(prepared.input), destination, prepared.video_options,
                                     prepared.audio_options, prepared.execution, request.publication, analysis)
            return replace(request, workdir=work, analysis=analysis, settings=settings, reference=original.input)
        settings = RecoverySettings(prepared.input, destination, prepared.audio_options, original.input, video=original.video_options)
        return replace(request, workdir=work, analysis=analysis, settings=settings)
    except (EncodeError, OSError, KeyError, TypeError) as exc:
        raise EncodeError(f"Cannot safely reuse {work}: {exc}\n{fallback}") from exc
