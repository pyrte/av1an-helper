"""Grain for av1an helper."""
from __future__ import annotations

import json
from pathlib import Path
from dataclasses import replace
import re
import shlex
import shutil
from typing import Any
from .encoders import video_params
from .models import Config, EncodeError
from .processes import captured


def grain_signaling(path: Path, ffmpeg: str, frames: int = 16) -> dict[str, int]:
    """Inspect a bounded packet sample; synthesis need not apply to every frame."""
    text = captured([ffmpeg, "-hide_banner", "-nostdin", "-v", "verbose", "-i", str(path),
                     "-map", "0:v:0", "-c:v", "copy", "-bsf:v", "trace_headers",
                     "-frames:v", str(frames), "-f", "null", "-"], timeout=60)
    flags = re.findall(r"\bfilm_grain_params_present\s+[01]+\s+=\s+([01])", text)
    if not flags:
        raise EncodeError(f"Cannot inspect AV1 grain signaling in {path}; FFmpeg needs AV1 trace_headers support")
    return {"sequence_headers": len(flags), "enabled_sequence_headers": flags.count("1"),
            "active_frame_headers": len(re.findall(r"\bapply_grain\s+1\s+=\s+1\b", text)),
            "packet_limit": frames}


def grain_requested(config: Config) -> bool:
    return bool(config.film_grain or float(dict(config.video_options.encoder_params).get("noise", "0")) > 0)

def grain_preflight(config: Config, tools: dict[str, str], work: Path, cache: set[tuple[Any, ...]]) -> None:
    """Exercise compiled grain controls once per build/settings in a batch."""
    if not grain_requested(config) or config.resume_workdir:
        return
    if config.video_options.dolby_vision_rpu or config.video_options.hdr10plus_json:
        config = replace(config, video_options=replace(config.video_options, dolby_vision_rpu=None, hdr10plus_json=None))
    encoder = tools["SvtAv1EncApp" if config.encoder in {"svt-av1", "svt-av1-hdr"} else "aomenc"]
    identities = []
    for executable in (encoder, tools["ffmpeg"]):
        binary = Path(executable).resolve()
        stat = binary.stat()
        identities.append((str(binary), stat.st_mtime_ns, stat.st_size))
    key = (*identities, tools["grain_build"], config.pix_format, tuple(video_params(config)))
    if key in cache:
        print("Film grain preflight: reuse successful capability check for this build/settings", flush=True)
        return
    print("Checking native film grain encoding and signaling...", flush=True)
    scratch = work / "grain-check"
    scratch.mkdir()
    source, encoded, stats = scratch / "input.y4m", scratch / "encoded.ivf", scratch / "stats.bin"
    log = work / "grain-preflight.log"
    def run(command: list[str]) -> None:
        with log.open("a", encoding="utf-8") as report:
            report.write(shlex.join(command) + "\n")
            try:
                report.write(captured(command, timeout=180) + "\n")
            except EncodeError as exc:
                report.write(str(exc) + "\n")
                raise
    try:
        run([tools["ffmpeg"], "-hide_banner", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
             "nullsrc=s=320x192:r=24:d=2,geq=lum=96+32*X/W:cb=128:cr=128,noise=alls=18:allf=t+u:all_seed=1234",
             "-pix_fmt", config.pix_format, "-strict", "-1", "-f", "yuv4mpegpipe", "-y", str(source)])
        if config.encoder in {"svt-av1", "svt-av1-hdr"}:
            base = [encoder, "-i", str(source), "-b", str(encoded), *video_params(config)]
            passes = [[]] if config.mode == "crf" else [["--pass", str(p), "--stats", str(stats)] for p in (1, 2)]
        else:
            base = [encoder, str(source), "-o", str(encoded), "--ivf",
                    "--bit-depth=" + ("10" if config.pix_format == "yuv420p10le" else "8"), *video_params(config)]
            passes = [["--passes=1"]] if config.mode == "crf" else [
                ["--passes=2", f"--pass={p}", f"--fpf={stats}"] for p in (1, 2)]
        for options in passes:
            run(base + options)
        signaling = grain_signaling(encoded, tools["ffmpeg"])
        # Low estimator levels can legitimately produce no active model, even
        # on this fixture. Sequence signaling still proves grain was enabled.
        if signaling["enabled_sequence_headers"] != signaling["sequence_headers"]:
            raise EncodeError("The controlled fixture lacks grain sequence signaling; the encoder may ignore grain controls")
        with log.open("a", encoding="utf-8") as report:
            report.write(json.dumps(signaling) + "\n")
    except EncodeError as exc:
        raise EncodeError(f"Film grain preflight failed before video encoding; inspect {log}:\n{exc}") from exc
    cache.add(key)
    shutil.rmtree(scratch)


def verify_grain(staged: Path, config: Config, tools: dict[str, str], work: Path) -> None:
    if not grain_requested(config) and not config.recover_workdir:
        return
    signaling = grain_signaling(staged, tools["ffmpeg"])
    if config.recover_workdir:
        retained = config.recover_workdir / ("encoded" + config.output.suffix.lower())
        original = grain_signaling(retained, tools["ffmpeg"])
        # Containers can carry duplicate sequence headers differently after a
        # remux, so compare enabled state and active frame headers in the sample.
        if (bool(original["enabled_sequence_headers"]), original["active_frame_headers"]) != (
                bool(signaling["enabled_sequence_headers"]), signaling["active_frame_headers"]):
            raise EncodeError("Retained AV1 grain signaling changed during recovery")
    elif signaling["enabled_sequence_headers"] != signaling["sequence_headers"]:
        raise EncodeError("Encoded AV1 sequence lacks requested film grain signaling; output was not published")
    (work / "grain-verification.json").write_text(json.dumps(signaling, indent=2) + "\n", encoding="utf-8")
    print(f"Grain check: {signaling['active_frame_headers']} active frame header(s) in a sample of up to "
          f"{signaling['packet_limit']} video packets; "
          f"sequence grain {'enabled' if signaling['enabled_sequence_headers'] else 'off'}", flush=True)

