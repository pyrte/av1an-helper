"""Read-only discovery, explicit output intent, and complete destination checks."""
from __future__ import annotations

from dataclasses import replace
import os
from pathlib import Path
import shlex

from .encoders import validate_video
from .models import (Config, EncodeError, ExecutionOptions,
                     JobPlan, RecoverRequest, Request, ResumeRequest, VideoOptions,
                     VmafRequest)
from .storage import should_skip_encode
from .vmaf import validate_vmaf_paths, vmaf_report_paths

CONTAINERS = {".mkv", ".webm", ".mp4"}
VIDEO_EXTENSIONS = {
    ".mkv", ".mp4", ".webm", ".mov", ".m4v", ".avi", ".mxf", ".wmv",
    ".flv", ".ts", ".mts", ".m2ts", ".mpg", ".mpeg", ".vob", ".ogv",
    ".ogm", ".3gp", ".ivf",
}


def validate_options(video, audio, execution) -> None:
    validate_video(video)
    if type(execution.workers) is not int or execution.workers < 0:
        raise EncodeError("--workers must be 0 or a positive integer")
    if type(execution.threads) is not int or not 1 <= execution.threads <= 64:
        raise EncodeError("--threads must be between 1 and 64")
    if execution.extra_split is not None and (type(execution.extra_split) is not int or execution.extra_split < 0):
        raise EncodeError("--extra-split must be zero or a positive frame count")
    if execution.split_method not in {None, "av-scenechange", "none"}:
        raise EncodeError("Invalid split method")
    if audio.mode not in {"copy", "opus"}:
        raise EncodeError("Audio mode must be copy or opus")
    if audio.mode == "copy" and audio.bitrate_bps is not None:
        raise EncodeError("--audio-bitrate requires --audio opus")
    seen = set()
    for index, mode, bitrate in audio.track_modes:
        if type(index) is not int or index < 0 or index in seen or mode not in {"copy", "opus"} or (bitrate is not None and (type(bitrate) is not int or bitrate <= 0 or mode != "opus")):
            raise EncodeError("Invalid or duplicate per-track audio override")
        seen.add(index)
    if audio.remap_surround and audio.mode != "opus" and not any(mode == "opus" for _, mode, _ in audio.track_modes):
        raise EncodeError("--opus-remap-surround requires --audio opus")


def validate_file(config: Config) -> None:
    source, destination = config.input, config.output
    if not source.is_file():
        raise EncodeError(f"Input file does not exist: {source}")
    if source == destination or (destination.exists() and os.path.samefile(source, destination)):
        raise EncodeError("Input and output must be different files")
    if not config.vmaf_only and destination.suffix.lower() not in CONTAINERS:
        raise EncodeError("Output must have a .mkv, .webm, or .mp4 extension; .mkv is recommended")
    if destination.exists() and not destination.is_file():
        raise EncodeError(f"Output is not a regular file: {destination}")
    if config.vmaf_only and not destination.is_file():
        raise EncodeError(f"Existing distorted video does not exist: {destination}")
    if config.operation in {"resume", "recover"} and destination.exists() and not config.overwrite:
        raise EncodeError(f"Output already exists; use --overwrite to replace it: {destination}")
    parent = destination.parent
    while not parent.exists():
        parent = parent.parent
    if not parent.is_dir():
        raise EncodeError(f"Output parent is not a directory: {parent}")
    if config.recover_workdir:
        recovery = config.recover_workdir
        encoded = recovery / ("encoded" + destination.suffix.lower())
        if not encoded.is_file():
            raise EncodeError(f"Completed encoded file not found: {encoded}")
        if destination == encoded or (destination.exists() and os.path.samefile(destination, encoded)):
            raise EncodeError("Recovery output must differ from the retained encoded file")
        if destination.is_relative_to(recovery):
            raise EncodeError("Recovery output must be outside the retained working directory")
    if config.resume_workdir:
        resume = config.resume_workdir
        if not resume.is_dir():
            raise EncodeError(f"Retained working directory does not exist: {resume}")
        if destination.is_relative_to(resume):
            raise EncodeError("Resume output must be outside the retained working directory")
        selected = resume / "selected-input.mkv"
        if selected.exists() and not os.path.samefile(source, selected):
            raise EncodeError(f"Resume with the already selected input: -i {shlex.quote(str(selected))}")
        if config.audio_tracks is not None:
            raise EncodeError("Resume reuses the previous track selection; omit --audio-tracks and use the previous selected input")
    if not config.vmaf_only and config.concat == "mkvmerge" and destination.suffix.lower() != ".mkv":
        raise EncodeError("--concat mkvmerge requires .mkv output")
    if config.reference_input is not None:
        reference = config.reference_input.resolve()
        if not reference.is_file():
            raise EncodeError(f"Original reference does not exist: {reference}")
        if reference == destination or (destination.exists() and os.path.samefile(reference, destination)):
            raise EncodeError("Output would replace the original reference")
    from .storage import paths_alias
    protected = [p for p in (config.execution.scenes,
                             config.analysis.model if config.analysis else None,
                             *(Path(value).expanduser() for value in (config.video_options.dolby_vision_rpu, config.video_options.hdr10plus_json) if value and value != "auto")) if p is not None]
    for path in protected:
        if paths_alias(path, source) or paths_alias(path, destination):
            raise EncodeError(f"Auxiliary path must not alias input/output media: {path}")
        if config.vmaf and any(paths_alias(path, report) for report in vmaf_report_paths(config).values()):
            raise EncodeError(f"Auxiliary path aliases a report: {path}")
    if config.vmaf and not should_skip_encode(config):
        validate_vmaf_paths(config, [source, destination, config.reference_input or source])
def discover_inputs(source: Path, output_dir: Path, recursive: bool) -> list[Path]:
    """Snapshot the batch before writing outputs; prune output and hidden trees."""
    excluded = output_dir if output_dir.is_relative_to(source) else None
    def eligible(path: Path) -> bool:
        return (not path.name.startswith(".") and path.suffix.lower() in VIDEO_EXTENSIONS
                and path.is_file() and (excluded is None or not path.resolve().is_relative_to(excluded)))

    if recursive:
        def walk_error(error: OSError) -> None:
            raise error
        found = []
        for parent, directories, filenames in os.walk(source, followlinks=False, onerror=walk_error):
            root = Path(parent)
            directories[:] = [name for name in directories if not name.startswith(".")
                              and (excluded is None or not (root / name).resolve().is_relative_to(excluded))]
            found.extend(path for name in filenames if eligible(path := root / name))
    else:
        found = [path for path in source.iterdir() if eligible(path)]
    return sorted(found, key=lambda path: (path.relative_to(source).as_posix().casefold(), path.as_posix()))


def plan_request(request: Request) -> JobPlan:
    """Resolve one operation and protect its complete media/report destination set."""
    operation = "encode"
    workdir = reference = None
    if isinstance(request, (ResumeRequest, RecoverRequest)):
        if request.settings is None:
            from .retained import resolve_reuse
            request = resolve_reuse(request)
        operation = "resume" if isinstance(request, ResumeRequest) else "recover"
        workdir = request.workdir.expanduser().resolve()
        reference = request.reference if isinstance(request, ResumeRequest) else request.settings.reference
        if reference is not None:
            reference = reference.expanduser().resolve()
        settings = request.settings
        if isinstance(request, ResumeRequest):
            source_spec, output_spec = settings.source, settings.destination
            video, audio, execution = settings.video, settings.audio, settings.execution
            batch_options = settings.batch
            if request.concat is not None:
                execution = replace(execution, concat=request.concat)
        else:
            from .models import InputSpec
            source_spec, output_spec = InputSpec(settings.source), settings.destination
            video, audio, execution = settings.video, settings.audio, ExecutionOptions()
            batch_options = settings.batch
        if request.output is not None:
            output_spec = replace(output_spec, path=request.output, directory=False)
        publication, analysis = request.publication, request.analysis
    elif isinstance(request, VmafRequest):
        if request.reference.expanduser().is_dir() or request.distorted.expanduser().is_dir():
            raise EncodeError("--vmaf-only requires specific reference and existing distorted video files")
        if request.batch.recursive or request.batch.fail_fast:
            raise EncodeError("--recursive and --fail-fast require an input directory")
        if request.container_hint is not None and request.distorted.expanduser().resolve().suffix.lower() != "." + request.container_hint:
            raise EncodeError("--output-format must match the specified output file extension")
        analysis = replace(request.analysis, log=request.analysis.log.expanduser().absolute() if request.analysis.log else None)
        if analysis.crop:
            from .preprocessing import crop_values
            crop_values(analysis.crop)
        job = Config(request.reference.expanduser().resolve(), request.distorted.expanduser().resolve(),
                     execution=request.execution, publication=request.publication, analysis=analysis, operation="vmaf")
        validate_file(job)
        return JobPlan((job,), dry_run=job.dry_run)
    else:
        source_spec, output_spec = request.source, request.destination
        video, audio, execution = request.video, request.audio, request.execution
        publication, analysis, batch_options = request.publication, request.analysis, request.batch
    if operation != "recover":
        validate_options(video, audio, execution)
    if analysis is not None:
        analysis = replace(analysis, log=analysis.log.expanduser().absolute() if analysis.log else None)
    source = source_spec.path.expanduser().resolve()
    destination = output_spec.path.expanduser().resolve()
    if source_spec.require_directory and not source.is_dir():
        raise EncodeError(f"Input directory does not exist: {source}")
    if not source.is_file() and not source.is_dir():
        raise EncodeError(f"Input file or directory does not exist: {source}")
    batch = source.is_dir()
    if batch and audio.track_modes:
        raise EncodeError("Per-track audio overrides require a single input file")
    if execution.scenes is not None:
        if batch:
            raise EncodeError("--scenes requires one input file")
        scenes = execution.scenes.expanduser().resolve()
        if scenes in {source, destination} or scenes.exists() and not scenes.is_file():
            raise EncodeError("Scene file must be separate from media paths")
        execution = replace(execution, scenes=scenes)
    for metadata in (video.dolby_vision_rpu, video.hdr10plus_json):
        if metadata and metadata != "auto" and batch:
            raise EncodeError("Explicit dynamic metadata files require a single input")

    if not batch and (batch_options.recursive or batch_options.fail_fast):
        raise EncodeError("--recursive and --fail-fast require an input directory")
    if batch and operation in {"resume", "recover"}:
        raise EncodeError("--recover-workdir and --resume-workdir require a specific input file")
    if output_spec.directory is True and destination.exists() and not destination.is_dir():
        raise EncodeError(f"Output directory is not a directory: {destination}")
    if batch:
        if output_spec.directory is False or destination.is_file() or (
                output_spec.directory is None and not destination.exists() and destination.suffix.lower() in CONTAINERS):
            raise EncodeError("An input directory requires an output directory, not a single output file; use --output-dir")
        if destination == source:
            raise EncodeError("Batch input and output directories must differ")
        output_directory = True
    else:
        output_directory = output_spec.directory is True or (output_spec.directory is None and (
            destination.is_dir() or (not destination.exists() and not destination.suffix)))
    if output_directory:
        suffix = output_spec.suffix if output_spec.suffix is not None else ".av1"
        if any(char in suffix for char in ("/", "\\", "\0")):
            raise EncodeError("--output-suffix must be filename text without path separators or NUL characters")
        extension = "." + (output_spec.format or "mkv")
    else:
        if output_spec.suffix is not None:
            raise EncodeError("--output-suffix requires an output directory")
        if output_spec.format is not None and destination.suffix.lower() != "." + output_spec.format:
            raise EncodeError("--output-format must match the specified output file extension")
    inputs = discover_inputs(source, destination, batch_options.recursive) if batch else [source]
    if not inputs:
        hint = "; add --recursive to include subdirectories" if not batch_options.recursive else ""
        raise EncodeError(f"No supported video files found in {source}{hint}")
    source_paths = {item.resolve() for item in inputs}
    source_files = {(item.stat().st_dev, item.stat().st_ino) for item in inputs}
    targets: dict[str, Path] = {}
    jobs = []
    for item in inputs:
        if output_directory:
            relative_parent = item.relative_to(source).parent if batch else Path()
            target = (destination / relative_parent / (item.stem + suffix + extension)).resolve()
        else:
            target = destination
        if target in source_paths or (target.is_file() and (target.stat().st_dev, target.stat().st_ino) in source_files):
            raise EncodeError(f"Output would replace an input file: {target}")
        key = str(target).casefold()
        if key in targets:
            raise EncodeError(f"Output filename collision: {targets[key]} and {item} both map to {target}; rename inputs or encode them individually")
        targets[key] = item
        job = Config(item.resolve(), target, video, audio, execution, publication, analysis, operation, workdir, reference)
        validate_file(job)
        jobs.append(job)
    if len(jobs) > 1 and analysis is not None and analysis.log is not None:
        raise EncodeError("--vmaf-log requires a single input file; batches use per-output report names")
    report_targets: set[str] = set()
    media = inputs + [job.output for job in jobs]
    if reference is not None:
        media.append(reference)
    for job in jobs:
        if job.vmaf and not should_skip_encode(job):
            validate_vmaf_paths(job, media)
            for target in vmaf_report_paths(job).values():
                key = str(target.resolve()).casefold()
                if key in report_targets:
                    raise EncodeError(f"VMAF report filename collision: {target}")
                report_targets.add(key)
    return JobPlan(tuple(jobs), batch, batch_options.fail_fast, publication.dry_run)
