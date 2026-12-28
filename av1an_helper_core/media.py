"""Media for av1an helper."""
from __future__ import annotations

from collections import Counter
from fractions import Fraction
from av1an_helper_core.models import replace_config as replace
import json
import math
from pathlib import Path
import re
import shutil
from typing import Any
from .models import Config, EncodeError
from .processes import captured, stream_process


OPUS_LAYOUTS = {
    "mono": 1, "stereo": 2, "3.0": 3, "quad": 4,
    "5.0": 5, "5.1": 6, "6.1": 7, "7.1": 8,
}


OPUS_SURROUND_REMAPS = {
    "5.0(side)": ("5.0", "FL-FL|FR-FR|FC-FC|SL-BL|SR-BR"),
    "5.1(side)": ("5.1", "FL-FL|FR-FR|FC-FC|LFE-LFE|SL-BL|SR-BR"),
}


LANGUAGE_ALIASES = dict(zip(
    "sqi hye eus mya zho ces nld fra kat deu ell isl mkd mri msa fas ron slk bod cym".split(),
    "alb arm baq bur chi cze dut fre geo ger gre ice mac mao may per rum slo tib wel".split(),
))


def same_language(before: str, after: str | None) -> bool:
    before, after = before.lower(), (after or "und").lower()
    return LANGUAGE_ALIASES.get(before, before) == LANGUAGE_ALIASES.get(after, after)


def probe(path: Path, ffprobe: str, *, count_packets: bool = False) -> dict[str, Any]:
    result = captured([ffprobe, "-v", "error", *(["-count_packets"] if count_packets else []),
                       "-show_streams", "-show_format", "-show_chapters", "-show_data_hash", "sha256",
                       "-of", "json", str(path)])
    try:
        return json.loads(result)
    except json.JSONDecodeError as exc:
        raise EncodeError(f"ffprobe returned invalid JSON for {path}") from exc


def streams(info: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return [s for s in info.get("streams", []) if s.get("codec_type") == kind]


def parse_aspect_ratio(value: Any, label: str = "sample aspect ratio (SAR)") -> Fraction | None:
    """Read exact ffprobe ratios without assuming that unspecified pixels are square."""
    if value is None or (isinstance(value, str) and value.strip().lower() in
                         {"", "n/a", "unknown", "unspecified", "reserved"}):
        return None
    match = re.fullmatch(r"([0-9]+)[:/]([0-9]+)", value.strip()) if isinstance(value, str) else None
    if not match or int(match[2]) == 0:
        raise EncodeError(f"Invalid {label}: {value!r}; expected positive N:D or N/D with a nonzero denominator")
    numerator, denominator = int(match[1]), int(match[2])
    return Fraction(numerator, denominator) if numerator else None


def aspect_ratio_text(ratio: Fraction | None) -> str:
    return f"{ratio.numerator}:{ratio.denominator}" if ratio is not None else "unknown"


def display_aspect_ratio(video: dict[str, Any], sar: Fraction) -> Fraction:
    width, height = video.get("width"), video.get("height")
    if type(width) is not int or type(height) is not int or width <= 0 or height <= 0:
        raise EncodeError(f"Cannot compute display aspect ratio from video dimensions {width!r}x{height!r}")
    return Fraction(width, height) * sar


def verify_dimensions(original: dict[str, Any], encoded: dict[str, Any]) -> None:
    for key in ("width", "height"):
        if original.get(key) != encoded.get(key):
            raise EncodeError(f"Video {key} changed unexpectedly: {original.get(key)} -> {encoded.get(key)}")


def selected_audio(info: dict[str, Any], config: Config) -> list[tuple[int, dict[str, Any]]]:
    tracks = streams(info, "audio")
    indices = range(len(tracks)) if config.audio_tracks is None else config.audio_tracks
    selected = []
    for index in indices:
        if not 0 <= index < len(tracks):
            available = f"0..{len(tracks) - 1}" if tracks else "none (input has no audio)"
            raise EncodeError(f"Audio track index {index} is unavailable; available audio indices: {available}")
        selected.append((index, tracks[index]))
    if any(index >= len(selected) for index, _, _ in config.audio_options.track_modes):
        raise EncodeError("Per-track audio override refers to an unavailable output track")
    return selected


def selection_dispositions(config: Config, info: dict[str, Any]) -> list[str]:
    # Explicit zeros prevent FFmpeg from marking the first kept track default
    # when the source's default track was intentionally removed.
    result = []
    for output_index, (_, track) in enumerate(selected_audio(info, config)):
        flags = "+".join(name for name, enabled in track.get("disposition", {}).items() if enabled)
        result += [f"-disposition:a:{output_index}", flags or "0"]
    return result


def audio_action(config: Config, index: int) -> tuple[str, int | None]:
    return next(((mode, bitrate) for idx, mode, bitrate in config.audio_options.track_modes if idx == index),
                (config.audio, config.audio_bitrate))

def output_audio_layout(config: Config, track: dict[str, Any], index: int = 0) -> str | None:
    layout = track.get("channel_layout")
    if audio_action(config, index)[0] == "opus" and config.opus_remap_surround and layout in OPUS_SURROUND_REMAPS:
        return OPUS_SURROUND_REMAPS[layout][0]
    return layout


def check_input(info: dict[str, Any], config: Config) -> None:
    videos = streams(info, "video")
    if len(videos) != 1 or videos[0].get("disposition", {}).get("attached_pic"):
        raise EncodeError("Input must have exactly one video stream and no cover-art video streams")
    parse_aspect_ratio(videos[0].get("sample_aspect_ratio"), "source SAR")
    if streams(info, "data"):
        raise EncodeError("Input contains data streams that av1an cannot preserve; remux the intended streams first")
    audio = selected_audio(info, config)
    for out_index, (index, track) in enumerate(audio):
        action, override_bitrate = audio_action(config, out_index)
        if action != "opus":
            continue
        layout = track.get("channel_layout", "unknown")
        output_layout = output_audio_layout(config, track, out_index)
        count = int(track.get("channels", 0))
        if OPUS_LAYOUTS.get(output_layout) != count:
            hint = ("Use --opus-remap-surround to relabel the surround channels as back channels without mixing, "
                    if layout in OPUS_SURROUND_REMAPS else "")
            raise EncodeError(
                f"Audio track {index} (source stream {track['index']}) has layout {layout!r} "
                f"with {count} channels. Exact layout preservation in Opus is unsupported. "
                + hint + "or use --audio copy to preserve the original layout. "
                "Supported Opus layouts: " + ", ".join(OPUS_LAYOUTS)
            )
        bitrate = override_bitrate or count * 64_000
        if not 500 <= bitrate <= count * 256_000:
            raise EncodeError(f"Opus bitrate for track {index} must be 500..{count * 256_000} bits/s. "
                              "Bare numbers are bits/s; use a k suffix for kbps (for example, 240k).")
    if config.output.suffix.lower() == ".webm":
        if streams(info, "attachment"):
            raise EncodeError("WebM cannot retain attachments; use .mkv")
        if any(s.get("codec_name") != "webvtt" for s in streams(info, "subtitle")):
            raise EncodeError("WebM requires WebVTT subtitles; use .mkv to preserve these subtitles")
        if any(audio_action(config, i)[0] == "copy" and s.get("codec_name") not in {"opus", "vorbis"} for i, (_, s) in enumerate(audio)):
            raise EncodeError("WebM audio must be Opus or Vorbis; select --audio opus or use .mkv")
    if config.output.suffix.lower() == ".mp4" and streams(info, "attachment"):
        raise EncodeError("MP4 cannot retain these attachments; use .mkv")


def audio_params(config: Config, info: dict[str, Any]) -> list[str]:
    if config.audio == "copy" and not config.audio_options.track_modes:
        return ["-c:a", "copy"] + selection_dispositions(config, info)
    result: list[str] = []
    for index, (_, track) in enumerate(selected_audio(info, config)):
        count = int(track["channels"])
        spec = f":a:{index}"
        mode, bitrate = audio_action(config, index)
        if mode == "copy":
            result += [f"-c{spec}", "copy"]
            continue
        result += [f"-c{spec}", "libopus", f"-b{spec}", str(bitrate or count * 64_000),
                   f"-vbr{spec}", "on", f"-application{spec}", "audio", f"-ar{spec}", "48000",
                   f"-channel_layout{spec}", output_audio_layout(config, track, index),
                   f"-mapping_family{spec}", "0" if count <= 2 else "1"]
        if output_audio_layout(config, track, index) != track["channel_layout"]:
            target, mapping = OPUS_SURROUND_REMAPS[track["channel_layout"]]
            result += [f"-filter{spec}", f"channelmap=map={mapping}:channel_layout={target}"]
    return (result or ["-c:a", "copy"]) + selection_dispositions(config, info)


def container_metadata(config: Config, info: dict[str, Any]) -> list[str]:
    """MP4 represents track names as handler_name rather than Matroska title."""
    result: list[str] = []
    if config.output.suffix.lower() == ".mp4":
        for index, (_, track) in enumerate(selected_audio(info, config)):
            title = track.get("tags", {}).get("title")
            if title:
                result += [f"-metadata:s:a:{index}", f"handler_name={title}"]
    return result


def selection_command(config: Config, info: dict[str, Any], ffmpeg: str, destination: Path) -> list[str]:
    """Stream-copy selected input tracks; av1an's audio-params cannot do mapping."""
    command = [ffmpeg, "-nostdin", "-v", "error", "-i", str(config.input)]
    for track in info.get("streams", []):
        if track.get("codec_type") != "audio":
            command += ["-map", f"0:{track['index']}"]
    for source_index, _ in selected_audio(info, config):
        command += ["-map", f"0:a:{source_index}"]
    command += ["-map_metadata", "0", "-map_chapters", "0", "-c", "copy"]
    return command + selection_dispositions(config, info) + ["-n", str(destination)]


def prepare_selection(config: Config, info: dict[str, Any], tools: dict[str, str], work: Path) -> tuple[Config, dict[str, Any]]:
    if config.audio_tracks is None:
        return config, info
    selected_input = work / "selected-input.mkv"
    print("Preparing selected tracks with a stream-copy remux...", flush=True)
    captured(selection_command(config, info, tools["ffmpeg"], selected_input), timeout=3600)
    selected_info = probe(selected_input, tools["ffprobe"])
    from dataclasses import replace as dc_replace
    copy_config = replace(config, audio_options=dc_replace(config.audio_options, mode="copy", bitrate_bps=None, track_modes=()), output=selected_input)
    verify_audio(info, selected_info, copy_config)
    # The remux has consumed the original indices. Its audio indices are now
    # 0..N-1 in the user's requested order, so later options use that order.
    return replace(config, input=selected_input, audio_tracks=None), selected_info


def duration(info: dict[str, Any]) -> float | None:
    try:
        value = float(info.get("format", {}).get("duration", "nan"))
        return value if math.isfinite(value) and value > 0 else None
    except (TypeError, ValueError):
        return None


def verify_audio(source: dict[str, Any], output: dict[str, Any], config: Config) -> None:
    original = [track for _, track in selected_audio(source, config)]
    encoded = streams(output, "audio")
    if len(original) != len(encoded):
        raise EncodeError(f"Audio track count changed: {len(original)} -> {len(encoded)}")
    for index, (before, after) in enumerate(zip(original, encoded)):
        prefix = f"Audio track {index}"
        mode, _ = audio_action(config, index)
        codec = "opus" if mode == "opus" else before.get("codec_name")
        if after.get("codec_name") != codec:
            raise EncodeError(f"{prefix}: expected codec {codec}, got {after.get('codec_name')}")
        if before.get("channels") != after.get("channels"):
            raise EncodeError(f"{prefix}: channel count changed")
        expected_layout = output_audio_layout(config, before, index)
        if expected_layout != after.get("channel_layout"):
            raise EncodeError(f"{prefix}: expected speaker layout {expected_layout}, got {after.get('channel_layout')}")
        if mode == "opus" and after.get("sample_rate") != "48000":
            raise EncodeError(f"{prefix}: expected 48000 Hz Opus audio")
        for key in ("language", "title"):
            expected = before.get("tags", {}).get(key)
            actual = after.get("tags", {}).get(key)
            if key == "title" and config.output.suffix.lower() == ".mp4":
                actual = actual or after.get("tags", {}).get("handler_name")
            matches = same_language(expected, actual) if key == "language" and expected else expected == actual
            if expected and expected != "und" and not matches:
                raise EncodeError(f"{prefix}: {key} changed: {expected!r} -> {actual!r}")
        for key in ("default", "forced"):
            if before.get("disposition", {}).get(key, 0) != after.get("disposition", {}).get(key, 0):
                raise EncodeError(f"{prefix}: {key} disposition changed")


def attachment_signatures(info: dict[str, Any]) -> Counter:
    signatures = Counter()
    for track in streams(info, "attachment"):
        filename = track.get("tags", {}).get("filename", "")
        digest = track.get("extradata_hash")
        if not digest:
            raise EncodeError(f"Cannot verify attachment {filename!r}: ffprobe did not return a SHA-256 hash")
        signatures[(filename, digest.lower())] += 1
    return signatures


def verify_attachments(source: dict[str, Any], output: dict[str, Any]) -> None:
    original, encoded = attachment_signatures(source), attachment_signatures(output)
    if original != encoded:
        missing = [name for name, _ in (original - encoded).elements()]
        extra = [name for name, _ in (encoded - original).elements()]
        raise EncodeError(f"Attachments missing or changed: {missing}; unexpected or changed attachments: {extra}")


def verify_output(source: dict[str, Any], output: dict[str, Any], config: Config, *,
                  reference_video: dict[str, Any] | None = None) -> None:
    videos = streams(output, "video")
    if len(videos) != 1 or videos[0].get("codec_name") != "av1":
        raise EncodeError("Output must contain exactly one AV1 video stream")
    original_video = reference_video if reference_video is not None else streams(source, "video")[0]
    verify_dimensions(original_video, videos[0])
    expected = parse_aspect_ratio(original_video.get("sample_aspect_ratio"), "source SAR")
    if expected is not None:
        actual = parse_aspect_ratio(videos[0].get("sample_aspect_ratio"), "output SAR")
        if expected != actual:
            raise EncodeError(f"Video SAR mismatch: expected {aspect_ratio_text(expected)}; actual {aspect_ratio_text(actual)}; "
                              "output cannot be published with incorrect picture proportions")
    verify_audio(source, output, config)
    before, after = streams(source, "subtitle"), streams(output, "subtitle")
    if [s.get("codec_name") for s in before] != [s.get("codec_name") for s in after]:
        raise EncodeError("Subtitle streams changed or were dropped")
    verify_attachments(source, output)
    if len(source.get("chapters", [])) != len(output.get("chapters", [])):
        raise EncodeError("Chapter count changed")
    original_duration, output_duration = duration(source), duration(output)
    if not output_duration:
        raise EncodeError("Output has no positive duration")
    if original_duration and abs(original_duration - output_duration) > 0.25:
        raise EncodeError(f"Duration changed: {original_duration:.3f}s -> {output_duration:.3f}s; possible sync error")


def audio_sample_duration(info: dict[str, Any], audio: list[tuple[int, dict[str, Any]]]) -> float:
    """Include a quarter second after the latest kept track's first timestamp."""
    def start_time(metadata: dict[str, Any], default: float = 0.0) -> float:
        try:
            value = float(metadata.get("start_time"))
            return value if math.isfinite(value) else default
        except (TypeError, ValueError):
            return default

    # Without -copyts, FFmpeg subtracts the container's initial timestamp.
    source_start = start_time(info.get("format", {}))
    delay = max((start_time(track, source_start) - source_start for _, track in audio), default=0.0)
    return 0.25 + max(0.0, delay)


def audio_preflight(config: Config, info: dict[str, Any], tools: dict[str, str], work: Path) -> None:
    """Exercise the real audio encoder and output muxer before expensive video work."""
    audio = selected_audio(info, config)
    if not audio and not any(streams(info, kind) for kind in ("subtitle", "attachment")):
        return
    # These auxiliary headers already came from a valid Matroska container.
    # Mapping sparse subtitles or packetless attachments into an audio sample can
    # make FFmpeg scan the whole movie despite output -t. The final encode keeps
    # them and verifies their stream codecs and attachment hashes as usual.
    source_formats = info.get("format", {}).get("format_name", "").split(",")
    same_matroska = config.output.suffix.lower() == ".mkv" and "matroska" in source_formats
    log = work / "audio-preflight.log"
    log.write_text("Audio/container preflight status: incomplete\n", encoding="utf-8")
    if same_matroska and any(streams(info, kind) for kind in ("subtitle", "attachment")):
        with log.open("a", encoding="utf-8") as report:
            report.write("Auxiliary container compatibility: existing Matroska headers; "
                         "subtitles and attachments are omitted from the audio sample. "
                         "The full encode retains and verifies these streams.\n")
        print("Auxiliary headers already use Matroska; testing audio without scanning subtitles or attachments.", flush=True)
    if same_matroska and not audio:
        with log.open("a", encoding="utf-8") as report:
            report.write("Audio/container preflight status: complete; no selected audio, "
                         "existing Matroska auxiliary streams will be copied and verified.\n")
        return
    sample = work / ("audio-check" + config.output.suffix.lower())
    sample_seconds = audio_sample_duration(info, audio)
    with log.open("a", encoding="utf-8") as report:
        report.write(f"Audio sample duration: {sample_seconds:.6f}s, including selected track start offsets.\n")
    if sample_seconds > 0.25:
        print(f"Audio sample extended to {sample_seconds:.3f}s to include delayed selected tracks.", flush=True)
    command = [tools["ffmpeg"], "-hide_banner", "-nostdin", "-nostats", "-v", "info",
               "-i", str(config.input), "-t", f"{sample_seconds:.6f}"]
    for index, _ in audio:
        command += ["-map", f"0:a:{index}"]
    if not same_matroska:
        command += ["-map", "0:s?", "-map", "0:t?"]
    command += ["-map_metadata", "0", "-map_chapters", "-1", "-c", "copy"]
    command += audio_params(config, info) + container_metadata(config, info) + ["-y", str(sample)]
    try:
        stream_process(command, work, log, lambda *args: None, timeout=60)
        sampled = probe(sample, tools["ffprobe"], count_packets=True)
        for index, track in enumerate(streams(sampled, "audio")):
            packets = str(track.get("nb_read_packets", "0"))
            if not packets.isdigit() or int(packets) == 0:
                raise EncodeError(f"Audio track {index}: no audio packets in the preflight sample "
                                  f"({sample_seconds:.6f}s); check source start times")
        verify_audio(info, sampled, config)
        if "mkvmerge" in tools and config.concat != "ffmpeg":
            mux_check = work / "mux-check.mkv"
            try:
                captured([tools["mkvmerge"], "--quiet", "-o", str(mux_check), str(sample)])
            except EncodeError as exc:
                raise EncodeError("mkvmerge muxing preflight failed before video encoding. If this is a locale error, "
                                  "retry with LC_ALL=C LANG=C; alternatively use --concat ffmpeg.\n" + str(exc)) from exc
            mux_check.unlink()
    except BaseException as exc:
        status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed"
        with log.open("a", encoding="utf-8") as report:
            report.write(f"Audio/container preflight status: {status}\n{exc}\n")
        if isinstance(exc, (EncodeError, OSError)):
            raise EncodeError(f"Audio/container preflight failed before video encoding: {exc}\n"
                              f"FFmpeg diagnostics retained in {log}") from exc
        raise
    with log.open("a", encoding="utf-8") as report:
        report.write("Audio/container preflight status: complete\n")
    sample.unlink()


def finalize_metadata(staged: Path, config: Config, info: dict[str, Any], tools: dict[str, str], *,
                      reference_video: dict[str, Any] | None = None) -> Path:
    metadata = container_metadata(config, info)
    # av1an skips its auxiliary-track mux when the input has no audio. Restore
    # source subtitles/attachments/chapters explicitly after --audio-tracks none.
    restore_extras = not streams(info, "audio")
    encoded_info = probe(staged, tools["ffprobe"])
    original_video = reference_video if reference_video is not None else streams(info, "video")[0]
    expected = parse_aspect_ratio(original_video.get("sample_aspect_ratio"), "source SAR")
    aspect = []
    if expected is not None:
        videos = streams(encoded_info, "video")
        if len(videos) != 1:
            raise EncodeError("Assembled output must contain exactly one video stream")
        actual = parse_aspect_ratio(videos[0].get("sample_aspect_ratio"), "assembled output SAR")
        message = f"Video SAR: expected {aspect_ratio_text(expected)}; observed {aspect_ratio_text(actual)}."
        if actual != expected:
            verify_dimensions(original_video, videos[0])
            dar = display_aspect_ratio(original_video, expected)
            aspect = ["-aspect:v:0", aspect_ratio_text(dar)]
            message += f" Restoring source SAR with a stream-copy remux (DAR {aspect_ratio_text(dar)})."
        print(message, flush=True)
        (staged.parent / "finalization.log").write_text(message + "\n", encoding="utf-8")
    try:
        verify_attachments(info, encoded_info)
    except EncodeError:
        restore_extras = True
        print("Restoring original attachments with a stream-copy remux...", flush=True)
    if [s.get("codec_name") for s in streams(info, "subtitle")] != [s.get("codec_name") for s in streams(encoded_info, "subtitle")]:
        restore_extras = True
    original_audio = [track for _, track in selected_audio(info, config)]
    encoded_audio = streams(encoded_info, "audio")
    repair_dispositions = len(original_audio) == len(encoded_audio) and any(
        before.get("disposition", {}).get(flag, 0) != after.get("disposition", {}).get(flag, 0)
        for before, after in zip(original_audio, encoded_audio) for flag in ("default", "forced"))
    if repair_dispositions:
        print("Restoring audio dispositions with a stream-copy remux...", flush=True)
    if not metadata and not restore_extras and not repair_dispositions and not aspect:
        return staged
    named = staged.with_name("named" + staged.suffix)
    command = [tools["ffmpeg"], "-nostdin", "-v", "error", "-i", str(staged)]
    if restore_extras:
        command += ["-i", str(config.input), "-map", "0:v:0", "-map", "0:a?", "-map", "1:s?", "-map", "1:t?",
                    "-map_metadata", "1", "-map_chapters", "1"]
    else:
        command += ["-map", "0", "-map_metadata", "0", "-map_chapters", "0"]
    captured(command + ["-c", "copy", *aspect, *metadata, *selection_dispositions(config, info), "-y", str(named)], timeout=3600)
    return named


def packet_interleave_backstep(path: Path, info: dict[str, Any], ffprobe: str, log: Path) -> float:
    """Measure file-order DTS regressions across continuous audio/video streams.

    Sparse subtitles are deliberately excluded. DTS, rather than PTS, allows
    normal video frame reordering without treating it as a muxing fault.
    """
    indices = {s["index"] for s in info.get("streams", [])
               if s.get("codec_type") in ("video", "audio") and "index" in s}
    highest = None
    largest = 0.0
    seen = set()

    def consume(line: str, _report: Any, _elapsed: float) -> None:
        nonlocal highest, largest
        fields = line.split(",")
        try:
            index, stamp = int(fields[0]), float(fields[1])
        except (ValueError, IndexError):
            return
        if index not in indices or not math.isfinite(stamp):
            return
        seen.add(index)
        if highest is not None:
            largest = max(largest, highest - stamp)
        highest = stamp if highest is None else max(highest, stamp)

    command = [ffprobe, "-v", "error", "-show_packets", "-show_entries", "packet=stream_index,dts_time",
               "-of", "csv=p=0", str(path.resolve())]
    stream_process(command, path.parent, log, consume, timeout=3600)
    if seen != indices:
        raise EncodeError(f"Cannot check packet interleaving: missing usable DTS for stream(s) {sorted(indices - seen)}")
    return largest


def finalize_interleaving(staged: Path, tools: dict[str, str]) -> Path:
    """Repair severe Matroska audio/video packet disorder before publication."""
    if staged.suffix.lower() != ".mkv":
        return staged
    info = probe(staged, tools["ffprobe"])
    if not streams(info, "audio"):
        return staged
    log = staged.parent / "finalization.log"
    print("Checking Matroska audio/video packet interleaving...", flush=True)
    gap = packet_interleave_backstep(staged, info, tools["ffprobe"], log)
    with log.open("a", encoding="utf-8") as report:
        report.write(f"Largest audio/video DTS backstep: {gap:.3f}s\n")
    if gap <= 10:
        return staged
    mkvmerge = tools.get("mkvmerge") or shutil.which("mkvmerge")
    if not mkvmerge:
        raise EncodeError(f"Matroska packet interleaving has a {gap:.1f}s backwards timestamp jump. "
                          "Install mkvmerge (MKVToolNix) and recover the retained encode; no output was published.")
    repaired = staged.with_name("interleaved.mkv")
    print(f"Repairing packet interleaving ({gap:.1f}s backstep) with a lossless mkvmerge remux...", flush=True)
    captured([mkvmerge, "--quiet", "-o", str(repaired), str(staged)], timeout=3600)
    fixed_info = probe(repaired, tools["ffprobe"])
    fixed_gap = packet_interleave_backstep(repaired, fixed_info, tools["ffprobe"], log)
    with log.open("a", encoding="utf-8") as report:
        report.write(f"Largest audio/video DTS backstep after remux: {fixed_gap:.3f}s\n")
    if fixed_gap > 10:
        raise EncodeError(f"Matroska packet interleaving still has a {fixed_gap:.1f}s backwards timestamp jump after remux")
    return repaired
