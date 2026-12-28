"""HDR source discovery, encoder metadata resolution, and output checks.

Color descriptions are not color-space conversions. Dynamic metadata is
supported only on a single, frame-aligned chunk and is verified after muxing.
"""
from __future__ import annotations
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
import json
import re
import shutil

from .models import Config, EncodeError
from .media import streams, probe
from .processes import captured

PRIMARIES = {"bt709": 1, "bt2020": 9, "smpte170m": 6, "smpte432": 12, "smpte431": 11}
TRANSFER = {"bt709": 1, "smpte170m": 6, "smpte2084": 16, "arib-std-b67": 18,
            "iec61966-2-1": 13, "bt2020-10": 14, "bt2020-12": 15}
MATRIX = {"bt709": 1, "smpte170m": 6, "bt470bg": 5, "bt2020nc": 9, "bt2020c": 10, "gbr": 0}
RANGES = {"tv": 0, "pc": 1}
COLOR_FIELDS = (("color-primaries", "color_primaries", PRIMARIES),
                ("transfer-characteristics", "color_transfer", TRANSFER),
                ("matrix-coefficients", "color_space", MATRIX),
                ("color-range", "color_range", RANGES))
COLOR_NAMES = {key for key, _, _ in COLOR_FIELDS} | {"mastering-display", "content-light"}
HDR_MODES = {"auto", "sdr", "hdr10", "hdr10plus", "dolby-vision", "hlg"}

def frame_side_data(path: Path, ffprobe: str) -> list[dict]:
    raw = captured([ffprobe, "-v", "error", "-select_streams", "v:0",
                    "-read_intervals", "%+#64", "-show_frames", "-show_entries",
                    "frame=side_data_list", "-of", "json", str(path)], timeout=120)
    try:
        return [item for frame in json.loads(raw).get("frames", [])
                for item in frame.get("side_data_list", [])]
    except (ValueError, TypeError, AttributeError) as exc:
        raise EncodeError("Could not inspect source HDR frame metadata") from exc

def side_type(side: dict) -> str:
    return str(side.get("side_data_type", "")).lower()

def first_side(sides, predicate):
    return next((s for s in sides if predicate(side_type(s))), None)

def classify(video: dict, sides: list[dict]) -> str:
    if first_side(sides, lambda t: "dovi" in t or "dolby vision" in t):
        return "dolby-vision"
    if first_side(sides, lambda t: "2094-40" in t or "hdr10+" in t):
        return "hdr10plus"
    if video.get("color_transfer") == "smpte2084":
        return "hdr10"
    if video.get("color_transfer") == "arib-std-b67":
        return "hlg"
    if first_side(sides, lambda t: "mastering display" in t or "content light" in t) or (
            video.get("color_transfer") in (None, "unknown", "unspecified", "reserved")
            and (video.get("color_primaries") == "bt2020" or video.get("color_space") in {"bt2020nc", "bt2020c"})):
        return "unknown-hdr"
    return "sdr"

def decimal_string(value) -> str:
    return format(float(Fraction(str(value))), ".10g")

def mastering_string(side: dict) -> str:
    try:
        def xy(name):
            return ",".join(decimal_string(side[f"{name}_{axis}"]) for axis in ("x", "y"))
        # SVT takes actual CIE xy fractions and luminance in cd/m².
        return (f"G({xy('green')})B({xy('blue')})R({xy('red')})"
                f"WP({xy('white_point')})L({decimal_string(side['max_luminance'])},"
                f"{decimal_string(side['min_luminance'])})")
    except (KeyError, ValueError, ZeroDivisionError, OverflowError) as exc:
        raise EncodeError("Incomplete or invalid mastering display metadata") from exc

def static_params(video: dict, sides: list[dict]) -> dict[str, str]:
    result = {}
    for flag, field, values in COLOR_FIELDS:
        if video.get(field) in values:
            result[flag] = str(values[video[field]])
    mastering = first_side(sides, lambda t: "mastering display" in t)
    if mastering:
        result["mastering-display"] = mastering_string(mastering)
    light = first_side(sides, lambda t: "content light" in t)
    if light:
        try:
            result["content-light"] = f"{int(light['max_content'])},{int(light['max_average'])}"
        except (KeyError, ValueError, TypeError) as exc:
            raise EncodeError("Invalid content light metadata") from exc
    return result

def validate_color_params(params):
    seen = set()
    for key, value in params:
        if key in seen or key not in COLOR_NAMES or not isinstance(value, str):
            raise EncodeError("Duplicate or unknown color parameter")
        seen.add(key)
        if key == "mastering-display":
            number = r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
            match = re.fullmatch(r"G\(("+number+r"),("+number+r")\)B\(("+number+r"),("+number+r")\)R\(("+number+r"),("+number+r")\)WP\(("+number+r"),("+number+r")\)L\(("+number+r"),("+number+r")\)", value)
            if not match or any(not 0 <= float(x) <= 1 for x in match.groups()[:8]) or not 0 <= float(match[10]) <= float(match[9]) <= 100000:
                raise EncodeError("Invalid --mastering-display; use G(x,y)B(x,y)R(x,y)WP(x,y)L(max,min)")
        elif key == "content-light":
            if not re.fullmatch(r"\d+,\d+", value) or any(not 0 <= int(x) <= 65535 for x in value.split(",")):
                raise EncodeError("--content-light expects MaxCLL,MaxFALL in 0..65535")
        elif not value.isdecimal() or int(value) > (1 if key == "color-range" else 255):
            raise EncodeError(f"Invalid --{key} CICP value")

def resolve_hdr(config: Config, info: dict, ffprobe: str) -> Config:
    """Resolve metadata per input before dependency checks. No disk writes."""
    video = streams(info, "video")[0]
    opts = config.video_options
    sides = list(video.get("side_data_list", []))
    # Frame metadata is not necessarily exposed by -show_streams.
    # Inspect PQ sources even when the container reports only HDR10.
    if video.get("color_transfer") in ("smpte2084", "arib-std-b67") or classify(video, sides) != "sdr":
        sides += frame_side_data(config.input, ffprobe)
    detected = classify(video, sides)
    if opts.hdr_mode == "auto" and detected == "unknown-hdr":
        raise EncodeError("HDR-like source metadata has no supported transfer tag; correct source signaling or explicitly specify HDR mode and CICP overrides")
    if opts.hdr_mode == "auto" and not (opts.dolby_vision_rpu or opts.hdr10plus_json) and detected == "dolby-vision" and first_side(sides, lambda t: "2094-40" in t or "hdr10+" in t):
        raise EncodeError("Both Dolby Vision and HDR10+ detected; explicitly select which dynamic HDR format to retain")
    mode = opts.hdr_mode if opts.hdr_mode != "auto" else detected
    if opts.hdr_mode == "auto":
        if opts.dolby_vision_rpu:
            mode = "dolby-vision"
        elif opts.hdr10plus_json:
            mode = "hdr10plus"
    if mode == "sdr" and detected != "sdr":
        raise EncodeError("--hdr sdr cannot turn HDR into SDR; tone mapping is not implemented")
    if mode != "sdr" and config.encoder == "libaom":
        raise EncodeError("HDR preservation currently requires SVT-AV1 or SVT-AV1-HDR")
    if mode != "sdr" and config.pix_format != "yuv420p10le":
        raise EncodeError("HDR encoding requires 10-bit output")
    if mode != "sdr":
        expected_transfer = "arib-std-b67" if mode == "hlg" else "smpte2084"
        overrides = dict(opts.color_params)
        if video.get("color_transfer") != expected_transfer and not (video.get("color_transfer") in (None, "unknown", "unspecified", "reserved") and overrides.get("transfer-characteristics") == ("18" if mode == "hlg" else "16")):
            raise EncodeError("Requested HDR mode requires a source with compatible transfer characteristics; no tone mapping is performed")
        if mode != "hlg" and video.get("color_primaries") != "bt2020" and not (video.get("color_primaries") in (None, "unknown", "unspecified", "reserved") and overrides.get("color-primaries") == "9"):
            raise EncodeError("HDR10-compatible output requires a BT.2020 source")
    if mode == "hdr10" and detected in {"dolby-vision", "hdr10plus"}:
        print(f"HDR: explicitly keeping HDR10 base layer; {detected} dynamic metadata will be discarded.")
    if (mode != "dolby-vision" and opts.dolby_vision_rpu) or (mode != "hdr10plus" and opts.hdr10plus_json):
        raise EncodeError("Dynamic metadata option conflicts with requested HDR mode")
    color = static_params(video, sides) if mode != "sdr" else {}
    color.update(opts.color_params)
    validate_color_params(color.items())
    if mode != "sdr":
        for name in ("color-primaries", "transfer-characteristics", "matrix-coefficients", "color-range"):
            if name not in color:
                raise EncodeError(f"Cannot determine HDR {name}; supply an explicit override")
        if color["transfer-characteristics"] != ("18" if mode == "hlg" else "16"):
            raise EncodeError("Conflicting transfer override for selected HDR format")
        if mode != "hlg" and (color["color-primaries"] != "9" or color["matrix-coefficients"] != "9"):
            raise EncodeError("HDR10-compatible output requires BT.2020 non-constant luminance signaling")
    rpu, plus = opts.dolby_vision_rpu, opts.hdr10plus_json
    execution = config.execution
    if mode == "sdr" and color.get("transfer-characteristics") in {"16", "18"}:
        raise EncodeError("HDR transfer signaling cannot be applied to SDR video without conversion")
    if mode in {"dolby-vision", "hdr10plus"}:
        if config.encoder != "svt-av1-hdr":
            raise EncodeError(f"{mode} requires --encoder svt-av1-hdr (or explicitly select --hdr hdr10 to discard dynamic metadata)")
        if config.output.suffix.lower() != ".mkv" or execution.concat == "ffmpeg":
            raise EncodeError("Dynamic HDR support requires MKV and mkvmerge concatenation")
        if config.mode != "crf":
            raise EncodeError("Dynamic HDR currently supports one-pass CRF encoding only")
        if opts.crop:
            raise EncodeError("Dynamic HDR cropping is not yet supported; use an uncropped source or --hdr hdr10 explicitly")
        if execution.workers not in (0, 1) or execution.scenes or execution.split_method not in (None, "none") or execution.extra_split not in (None, 0):
            raise EncodeError("Dynamic HDR requires a single chunk: --workers 1 --split-method none --extra-split 0")
        execution = replace(execution, workers=1, split_method="none", extra_split=0, concat="mkvmerge")
        if mode == "dolby-vision":
            if not rpu:
                rpu = "auto"
            record = first_side(sides, lambda t: "configuration record" in t)
            if record and record.get("dv_profile") not in (7, 8, 10):
                raise EncodeError("Only HDR10-compatible Dolby Vision profiles 7, 8 and 10 are supported")
            if rpu == "auto" and (video.get("codec_name") != "hevc" or config.input.suffix.lower() != ".mkv"):
                raise EncodeError("Automatic RPU extraction requires HEVC in MKV; supply a prepared compatible RPU")
        else:
            plus = plus or "auto"
            if plus == "auto" and (video.get("codec_name") != "hevc" or config.input.suffix.lower() != ".mkv"):
                raise EncodeError("Automatic HDR10+ extraction requires HEVC in MKV; supply prepared JSON")
    return replace(config, video_options=replace(opts, hdr_mode=mode, color_params=tuple(color.items()),
                                                  dolby_vision_rpu=rpu, hdr10plus_json=plus), execution=execution)

def count_frames(path: Path, ffprobe: str) -> int:
    value = captured([ffprobe, "-v", "error", "-select_streams", "v:0", "-count_frames",
                      "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(path)], timeout=14400).strip()
    try:
        result = int(value)
        if result <= 0:
            raise ValueError
        return result
    except ValueError as exc:
        raise EncodeError("Unable to confirm decoded video frame count") from exc

def prepare_dynamic(config: Config, tools: dict, work: Path) -> Config:
    """Stage a metadata file with validated frame count in the retained workdir."""
    opts = config.video_options
    mode = opts.hdr_mode
    if mode not in {"dolby-vision", "hdr10plus"}:
        return config
    source = config.input
    if mode == "dolby-vision":
        target = work / "dolby-vision.rpu.bin"
        dovi = tools["dovi_tool"]
        source_video = streams(probe(source, tools["ffprobe"]), "video")[0]
        record = first_side(source_video.get("side_data_list", []), lambda t: "configuration record" in t)
        if opts.dolby_vision_rpu == "auto" or (record and record.get("dv_profile") == 7):
            original = work / "source.rpu.bin"
            captured([dovi, "extract-rpu", str(source), "-o", str(original)], timeout=3600)
            description = captured([dovi, "info", "-i", str(original), "-s"])
            if "FEL" in description.upper():
                raise EncodeError("Profile 7 FEL enhancement-layer video cannot be preserved; use a prepared RPU only with a correctly baked base layer")
            if not re.search(r"Profile\s*:?\s*(?:7.*MEL|8)", description, re.I):
                raise EncodeError("Could not establish that source Dolby Vision is Profile 7 MEL or Profile 8")
        if opts.dolby_vision_rpu == "auto":
            captured([dovi, "-m", "2", "extract-rpu", str(source), "-o", str(target)], timeout=3600)
        else:
            shutil.copyfile(Path(opts.dolby_vision_rpu).expanduser().resolve(), target)
        description = captured([dovi, "info", "-i", str(target), "-s"])
        frames = re.search(r"\bFrames\s*:\s*(\d+)", description, re.I)
        if not frames or not re.search(r"Profile\s*:?\s*8", description, re.I):
            raise EncodeError("RPU must be converted to Profile 8-compatible metadata; cannot verify the supplied file")
        metadata_count = int(frames[1])
        opts = replace(opts, dolby_vision_rpu=str(target))
    else:
        target = work / "hdr10plus.json"
        if opts.hdr10plus_json == "auto":
            captured([tools["hdr10plus_tool"], "extract", str(source), "-o", str(target)], timeout=3600)
        else:
            shutil.copyfile(Path(opts.hdr10plus_json).expanduser().resolve(), target)
        try:
            records = json.loads(target.read_text())["SceneInfo"]
            if not isinstance(records, list) or any(row.get("SequenceFrameIndex") != i for i, row in enumerate(records)):
                raise ValueError("non-contiguous sequence indices")
            metadata_count = len(records)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise EncodeError("HDR10+ JSON must contain contiguous per-frame SceneInfo records") from exc
        opts = replace(opts, hdr10plus_json=str(target))
    if metadata_count != count_frames(source, tools["ffprobe"]):
        raise EncodeError("Dynamic metadata count differs from decoded video frames")
    print(f"HDR: staged {metadata_count} frame-aligned metadata records at {target}", flush=True)
    return replace(config, video_options=opts)

def verify_single_chunk(config: Config, cache: Path) -> None:
    if config.video_options.hdr_mode not in {"dolby-vision", "hdr10plus"}:
        return
    try:
        chunks = json.loads((cache / "chunks.json").read_text())
    except (OSError, ValueError) as exc:
        raise EncodeError("Cannot verify that dynamic HDR was encoded as a single chunk") from exc
    if not isinstance(chunks, list) or len(chunks) != 1:
        raise EncodeError("Av1an produced more than one chunk for dynamic HDR; refusing publication to avoid metadata misalignment")

def verify_hdr(config: Config, path: Path, tools: dict) -> None:
    opts = config.video_options
    if not opts.color_params and opts.hdr_mode not in {"dolby-vision", "hdr10plus", "hdr10", "hlg"}:
        return
    video = streams(probe(path, tools["ffprobe"]), "video")[0]
    sides = list(video.get("side_data_list", [])) + frame_side_data(path, tools["ffprobe"])
    expected = dict(opts.color_params)
    actual = static_params(video, sides)
    for key, value in expected.items():
        observed = actual.get(key)
        if key == "mastering-display" and observed:
            numbers = lambda s: [float(x) for x in re.findall(r"\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", s)]
            a,b = numbers(value), numbers(observed)
            if len(a) == len(b) == 10 and all(abs(x-y) <= (0.0001 if i < 8 else 0.01) for i,(x,y) in enumerate(zip(a,b))):
                continue
        if observed != value:
            raise EncodeError(f"HDR/color verification failed for {key}: expected {value}, observed {observed}")
    if opts.hdr_mode in {"hdr10", "hlg"} and classify(video, sides) != opts.hdr_mode:
        raise EncodeError(f"Encoded video does not have the requested {opts.hdr_mode} signaling")
    if opts.hdr_mode in {"dolby-vision", "hdr10plus"}:
        detected = classify(video, sides)
        if detected != opts.hdr_mode:
            raise EncodeError(f"Dynamic HDR metadata missing after muxing: expected {opts.hdr_mode}, detected {detected}")
        if opts.hdr_mode == "dolby-vision":
            record = first_side(sides, lambda t: "configuration record" in t)
            if not record or record.get("dv_profile") != 10 or record.get("dv_bl_signal_compatibility_id") != 1:
                raise EncodeError("AV1 Dolby Vision output lacks verified Profile 10.1 signaling")
        raw = captured([tools["ffprobe"], "-v", "error", "-select_streams", "v:0", "-show_frames",
                        "-show_entries", "frame=best_effort_timestamp_time:frame_side_data=side_data_type",
                        "-of", "json", str(path)], timeout=14400)
        try:
            frames = json.loads(raw).get("frames", [])
        except (ValueError, AttributeError) as exc:
            raise EncodeError("Invalid decoded dynamic HDR metadata report") from exc
        predicate = (lambda s: "dovi" in s or "dolby vision" in s) if opts.hdr_mode == "dolby-vision" else (lambda s: "2094-40" in s or "hdr10+" in s)
        if not frames or any(not first_side(frame.get("side_data_list", []), predicate) for frame in frames):
            raise EncodeError("Dynamic HDR metadata is absent from one or more decoded AV1 frames")
        if len(frames) != count_frames(config.input, tools["ffprobe"]):
            raise EncodeError("Dynamic HDR output frame count differs from input")
    if opts.hdr_mode in {"hdr10", "hlg", "dolby-vision", "hdr10plus"} and video.get("pix_fmt") != "yuv420p10le":
        raise EncodeError("Encoded HDR output is not 10-bit YUV 4:2:0")
    print(f"HDR/color verification passed ({opts.hdr_mode}).", flush=True)
