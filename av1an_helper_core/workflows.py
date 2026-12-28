"""Explicit per-operation workflows, shared verification, and batch execution."""
from __future__ import annotations

import shlex
from dataclasses import replace as dc_replace
import shutil
import sys
from pathlib import Path
from typing import Any

from .audio_selection import (AudioSelectionContext, AudioTrackIdentity,
                              capture_reference, resolve_selection)
from .encoders import build_command
from .grain import grain_preflight, verify_grain
from .hdr import prepare_dynamic, resolve_hdr, verify_hdr, verify_single_chunk
from .preprocessing import cropped_video, detect_crop
from .media import (aspect_ratio_text, audio_action, audio_preflight, check_input, display_aspect_ratio,
                    duration, finalize_interleaving, finalize_metadata, output_audio_layout, parse_aspect_ratio,
                    prepare_selection, probe, selected_audio, selection_command, streams, verify_output)
from .models import Config, EncodeError, EncodeJob, JobPlan, JobResult, replace_config as replace
from .processes import run_av1an
from .retained import begin_state, check_resume, prepare_state, set_stage
from .storage import cleanup_workdir, create_workdir, publish, recover_encoded, should_skip_encode
from .tools import dependencies, resolve_vmaf_threads
from .vmaf import (check_comparison, comparison_video, print_vmaf_plan, run_vmaf,
                   validate_vmaf_paths, vmaf_preflight, vmaf_report_paths)


def analyze_job(config: Config) -> JobResult:
    work = None
    success = False
    stage = "probe"
    try:
        tools = dependencies(config, {})
        reference_info = probe(config.input, tools["ffprobe"])
        check_comparison(reference_info, probe(config.output, tools["ffprobe"]), config.analysis)
        validate_vmaf_paths(config)
        threads, reason = resolve_vmaf_threads(config)
        print_vmaf_plan(config, config.input, tools["ffmpeg"], threads, reason)
        if config.dry_run:
            print("Dry run: check libvmaf/model and decoded frame timelines during an actual run; no files written.")
            return JobResult(0, config.output)
        work = create_workdir(config.output, "vmaf", vmaf_report_paths(config)["log"].parent)
        print(f"VMAF working files: {work}", flush=True)
        stage = "preflight"
        vmaf_preflight(config, reference_info, tools, work, threads)
        stage = "vmaf"
        run_vmaf(config, config.input, reference_info, tools, work, threads, reason)
        success = True
        return JobResult(0, config.output, work)
    except KeyboardInterrupt:
        print("\nVMAF interrupted; existing media preserved.", file=sys.stderr)
        return JobResult(130, config.output, work, stage)
    except (EncodeError, OSError) as exc:
        print(f"VMAF failed; existing media preserved: {exc}", file=sys.stderr)
        return JobResult(1, config.output, work, stage)
    finally:
        cleanup_workdir(work, success, config.keep_temp)
        if work is not None and (not success or config.keep_temp):
            print(f"VMAF working files retained: {work}", file=sys.stderr)


def print_audio_plan(config: Config, info: dict[str, Any]) -> None:
    for output_index, (index, track) in enumerate(selected_audio(info, config)):
        mode, bitrate = audio_action(config, output_index)
        action = "copy" if mode == "copy" else f"Opus VBR {(bitrate or track['channels'] * 64_000) / 1000:g} kbps, 48 kHz"
        if output_audio_layout(config, track, output_index) != track.get("channel_layout"):
            action += f", remap {track['channel_layout']} -> {output_audio_layout(config, track, output_index)} (SL/SR -> BL/BR)"
        identity = AudioTrackIdentity.from_track(track)
        print(f"Audio {index} (stream {track['index']}, {identity.describe()}) -> output audio {output_index}: {track.get('channel_layout', 'unknown')} "
              f"({track.get('channels', '?')} channels) -> {action}", flush=True)
    if not selected_audio(info, config):
        print("Audio: no tracks kept", flush=True)


def preview_encode(job: EncodeJob, tools: dict[str, str]) -> None:
    config, info = job.prepared, job.prepared_info
    if config.output.suffix.lower() == ".mkv":
        print("Dry run: check audio/video packet interleaving after finalization; repair severe disorder with mkvmerge if needed.")
    video = cropped_video(streams(job.reference_info, "video")[0], config.video_options.crop)
    sar = parse_aspect_ratio(video.get("sample_aspect_ratio"), "source SAR")
    if sar is not None:
        print(f"Dry run: preserve source SAR {aspect_ratio_text(sar)}; if assembled SAR is missing or differs, "
              f"stream-copy remux with -aspect:v:0 {aspect_ratio_text(display_aspect_ratio(video, sar))}, "
              "then re-probe and verify exact SAR before publication.")
    if config.recover_workdir:
        print(f"Dry run: repair and verify {config.recover_workdir / ('encoded' + config.output.suffix.lower())}, then publish {config.output}")
        return
    planned_work = config.output.parent / ("." + config.output.stem + ".encode-TEMP")
    print("Dry run: TEMP below represents a unique working directory created during an actual run.")
    if config.film_grain:
        print("Dry run: inspect assembled AV1 grain signaling; "
              + ("reuse completed chunks without a grain encode preflight." if config.resume_workdir
                 else "run a short native grain capability preflight before encoding."))
    if config.audio_tracks is not None and not config.resume_workdir:
        selected_input = planned_work / "selected-input.mkv"
        print(shlex.join(selection_command(config, info, tools["ffmpeg"], selected_input)))
        info = {**info, "streams": [stream for stream in info.get("streams", []) if stream.get("codec_type") != "audio"]
                + [stream for _, stream in selected_audio(info, config)]}
        config = replace(config, input=selected_input, audio_tracks=None)
    opts = config.video_options
    if opts.hdr_mode in {"dolby-vision", "hdr10plus"}:
        print("Dry run: stage dynamic metadata, verify decoded frame count, and encode one unsplit chunk.")
        opts = dc_replace(opts, dolby_vision_rpu=str(planned_work / "dolby-vision.rpu.bin") if opts.dolby_vision_rpu else None,
                          hdr10plus_json=str(planned_work / "hdr10plus.json") if opts.hdr10plus_json else None)
        config = replace(config, video_options=opts)
    print(shlex.join(build_command(config, info, tools, planned_work)))
    print(f"Then verify and publish: {config.output}")


def assemble_fresh(job: EncodeJob, tools: dict[str, str], work: Path,
                   grain_cache: set[tuple[Any, ...]]) -> tuple[EncodeJob, Path]:
    config, info = job.prepared, job.prepared_info
    grain_preflight(config, tools, work, grain_cache)
    print("Checking audio layouts and container compatibility...", flush=True)
    audio_preflight(config, info, tools, work)
    config, info = prepare_selection(config, info, tools, work)
    prepared = EncodeJob(job.original, job.reference_info, config, info, job.audio_mapping)
    prepare_state(work, config, info)
    set_stage(work, "encoding")
    command = build_command(config, info, tools, work)
    print(shlex.join(command), flush=True)
    run_av1an(command, work)
    verify_single_chunk(config, work / "av1an")
    set_stage(work, "assembled")
    return prepared, work / ("encoded" + config.output.suffix.lower())


def assemble_resume(job: EncodeJob, tools: dict[str, str], work: Path) -> Path:
    command = build_command(job.prepared, job.prepared_info, tools, work)
    print(shlex.join(command), flush=True)
    run_av1an(command, work)
    verify_single_chunk(job.prepared, job.prepared.resume_workdir / "av1an")
    return work / ("encoded" + job.prepared.output.suffix.lower())


def assemble_recovery(job: EncodeJob, work: Path) -> Path:
    print("Checking retained encode and original attachments...", flush=True)
    verify_single_chunk(job.prepared, job.prepared.recover_workdir / "av1an")
    return recover_encoded(job.prepared, work)


def mark_failure(work: Path | None, status: str) -> None:
    if work is not None:
        try:
            set_stage(work, status)
        except (EncodeError, OSError):
            # Atomic updates leave the previous valid manifest; retain the
            # primary failure and its diagnostics rather than masking it.
            pass


def execute_job(config: Config, grain_cache: set[tuple[Any, ...]] | None = None, *,
                audio_selection: AudioSelectionContext | None = None) -> JobResult:
    if config.vmaf_only:
        return analyze_job(config)
    work = None
    success = published = False
    stage = "probe"
    reference = config.reference_input or config.input
    try:
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            raise EncodeError("Missing executable on PATH: ffprobe")
        info = probe(config.input, ffprobe)
        reference_info = probe(reference, ffprobe) if reference != config.input else info
        dynamic_selection = audio_selection is not None and config.operation == "encode" and bool(config.audio_tracks)
        if dynamic_selection:
            stage = "audio-selection"
            if audio_selection.reference is not None:
                print(f"Audio selection reference: {audio_selection.reference.source}", flush=True)
                resolution = resolve_selection(info, audio_selection.reference)
                print(f"Audio structure: {'changed; resolving recorded tracks' if resolution.structure_changed else 'unchanged; keeping recorded indices'}", flush=True)
                for reason in resolution.reasons:
                    print(reason, flush=True)
                config = replace(config, audio_tracks=resolution.indices)
        check_input(info, config)
        reference_videos = streams(reference_info, "video")
        if len(reference_videos) != 1:
            raise EncodeError("Original source must have exactly one video stream")
        parse_aspect_ratio(reference_videos[0].get("sample_aspect_ratio"), "source SAR")
        if config.operation == "encode":
            config = resolve_hdr(config, info, ffprobe)
            crop = config.video_options.crop
            if crop == "auto":
                ffmpeg = shutil.which("ffmpeg")
                if not ffmpeg:
                    raise EncodeError("Automatic cropping requires ffmpeg")
                crop = detect_crop(config.input, reference_videos[0], duration(info), ffmpeg)
                config = replace(config, video_options=dc_replace(config.video_options, crop=crop))
            cropped_video(reference_videos[0], crop)
        if config.analysis and config.video_options.crop:
            config = replace(config, analysis=dc_replace(config.analysis, crop=config.video_options.crop))
        if dynamic_selection and audio_selection.reference is None:
            audio_selection.reference = capture_reference(config, info)
            print(f"Audio selection reference: {config.input}", flush=True)
            print("Audio structure: reference recorded after input validation", flush=True)
        job = EncodeJob(config, reference_info, config, info,
                        tuple(index for index, _ in selected_audio(info, config)))
        if config.resume_workdir:
            completed = check_resume(config, info, ffprobe)
            print(f"Resume: reuse {completed} completed video chunks from {config.resume_workdir}", flush=True)
        tools = dependencies(config, info)
        if config.vmaf:
            if config.dry_run:
                comparison_video(reference_info, config.analysis)
            validate_vmaf_paths(config, [config.input, reference, config.output])
            vmaf_threads, vmaf_reason = resolve_vmaf_threads(config)
            print_vmaf_plan(config, reference, tools["ffmpeg"], vmaf_threads, vmaf_reason)
        if config.recover_workdir:
            print(f"Recovery: reuse completed encode from {config.recover_workdir}; no video/audio encoding", flush=True)
        else:
            print(f"Video: {config.encoder}, speed {config.speed}, "
                  f"{'one-pass quality ' + str(config.crf) if config.mode == 'crf' else 'two-pass VBR ' + str(config.video_bitrate) + ' kbps'}", flush=True)
            if config.film_grain:
                print(f"Film grain: native estimation, level {config.film_grain}; source denoising: "
                      f"{'on' if config.film_grain_denoise else 'off'}", flush=True)
        opts = config.video_options
        if opts.tune is not None:
            print(f"Tune: {opts.tune}")
        print(f"Video format: {config.pix_format}; HDR: {opts.hdr_mode}; workers: {config.workers or 'auto'}; threads/LP: {config.threads}")
        if opts.crop:
            print(f"Crop: {opts.crop} (source {reference_videos[0]['width']}x{reference_videos[0]['height']})")
        for flag, value in opts.color_params:
            print(f"Color: {flag} = {value}")
        if opts.encoder_params:
            print("SVT tuning: " + ", ".join(f"{key}={value}" for key, value in opts.encoder_params))
        print_audio_plan(config, info)
        if config.dry_run:
            preview_encode(job, tools)
            return JobResult(0, config.output)
        work = create_workdir(config.output, "encode")
        print(f"Working files: {work}", flush=True)
        if config.operation == "encode":
            stage = "dynamic-metadata"
            if config.video_options.hdr_mode in {"dolby-vision", "hdr10plus"}:
                if any(c.isspace() or c in "'\"" for c in str(work)):
                    raise EncodeError("Dynamic HDR workdir path cannot contain whitespace or quotes; choose an output directory without them")
                config = prepare_dynamic(config, tools, work)
                job = EncodeJob(config, reference_info, config, info, job.audio_mapping)
            begin_state(work, config, info, tools)
            set_stage(work, "preflight")
        stage = "assembly"
        if config.operation == "recover":
            staged = assemble_recovery(job, work)
        elif config.operation == "resume":
            staged = assemble_resume(job, tools, work)
        else:
            job, staged = assemble_fresh(job, tools, work, grain_cache if grain_cache is not None else set())
        prepared, prepared_info = job.prepared, job.prepared_info
        stage = "finalization"
        reference_video = cropped_video(streams(job.reference_info, "video")[0], prepared.video_options.crop)
        staged = finalize_metadata(staged, prepared, prepared_info, tools, reference_video=reference_video)
        staged = finalize_interleaving(staged, tools)
        stage = "verification"
        verify_output(prepared_info, probe(staged, tools["ffprobe"]), prepared, reference_video=reference_video)
        verify_grain(staged, prepared, tools, work)
        verify_hdr(prepared, staged, tools)
        set_stage(work, "verified")
        stage = "publication"
        publish(staged, config.output, config.overwrite)
        published = True
        print(f"Verified output: {config.output}", flush=True)
        set_stage(work, "published")
        if config.vmaf:
            stage = "vmaf"
            # Optional analysis must not prevent a verified video from being saved.
            print("Checking libvmaf and the selected quality model for the saved video...", flush=True)
            vmaf_preflight(config, reference_info, tools, work, vmaf_threads)
            run_vmaf(prepared, reference, reference_info, tools, work, vmaf_threads, vmaf_reason)
        stage = "completion"
        set_stage(work, "complete")
        success = True
        if config.keep_temp:
            print(f"Kept working files: {work}")
        return JobResult(0, config.output, work, media_published=True)
    except KeyboardInterrupt:
        mark_failure(work, "interrupted")
        print("\nEncoding succeeded; " + ("VMAF" if stage == "vmaf" else stage) + " interrupted. Completed output preserved: " + str(config.output)
              if published else "\nEncoding interrupted.", file=sys.stderr)
        return JobResult(130, config.output, work, stage, published)
    except (EncodeError, OSError) as exc:
        if work is not None and stage in {"finalization", "verification"}:
            try:
                with (work / "finalization.log").open("a", encoding="utf-8") as log:
                    log.write(f"{stage.capitalize()} failed: {exc}\n")
            except OSError:
                pass
        mark_failure(work, "failed")
        print(f"Encoding succeeded; {'VMAF' if stage == 'vmaf' else stage} failed. Completed output preserved: {config.output}\nError: {exc}"
              if published else f"Error: {exc}", file=sys.stderr)
        return JobResult(1, config.output, work, stage, published)
    finally:
        cleanup_workdir(work, success, config.keep_temp)
        if work is not None and not success:
            print(f"Working files retained: {work}", file=sys.stderr)


def analyze_file(config: Config) -> int:
    return analyze_job(config).exit_code


def encode_file(config: Config, grain_cache: set[tuple[Any, ...]] | None = None, *,
                audio_selection: AudioSelectionContext | None = None) -> int:
    return execute_job(config, grain_cache, audio_selection=audio_selection).exit_code


def run_plan(plan: JobPlan) -> int:
    jobs = plan.jobs
    if not plan.batch:
        if should_skip_encode(jobs[0]):
            print(f"Skipping {jobs[0].input}: output already exists: {jobs[0].output}", flush=True)
            return 0
        return encode_file(jobs[0])
    print(f"Batch: {len(jobs)} video file(s), processed one at a time", flush=True)
    succeeded = 0
    skipped = 0
    failed = []
    interrupted = False
    grain_cache: set[tuple[Any, ...]] = set()
    audio_selection = AudioSelectionContext()
    for index, config in enumerate(jobs, 1):
        print(f"\n[{index}/{len(jobs)}] {config.input} -> {config.output}", flush=True)
        if should_skip_encode(config):
            print(f"Skipping {config.input}: output already exists: {config.output}", flush=True)
            skipped += 1
            continue
        if config.operation == "encode" and config.audio_tracks:
            status = encode_file(config, grain_cache if config.film_grain else None,
                                 audio_selection=audio_selection)
        else:
            status = encode_file(config, grain_cache) if config.film_grain else encode_file(config)
        if status == 0:
            succeeded += 1
        else:
            failed.append(config.input)
            if status == 130:
                interrupted = True
            if interrupted or plan.fail_fast:
                break
    pending = len(jobs) - succeeded - len(failed) - skipped
    label = "Dry-run summary" if plan.dry_run else "Batch summary"
    print(f"\n{label}: {succeeded} {'planned' if plan.dry_run else 'succeeded'}, {len(failed)} failed, {pending} not processed, {skipped} skipped", flush=True)
    for path in failed:
        print(f"Failed input: {path}", file=sys.stderr)
    return 130 if interrupted else 1 if failed else 0

