"""Conservative crop detection and validation; never alter frame cadence."""
from __future__ import annotations

from collections import Counter
import re
from .models import EncodeError
from .processes import captured

def crop_values(value: str) -> tuple[int, int, int, int]:
    if not re.fullmatch(r"\d+:\d+:\d+:\d+", value):
        raise EncodeError("--crop must be auto or width:height:x:y")
    w, h, x, y = map(int, value.split(":"))
    if min(w, h) < 2 or any(n % 2 for n in (w, h, x, y)):
        raise EncodeError("Crop dimensions and offsets must be even for YUV 4:2:0")
    return w, h, x, y

def cropped_video(video: dict, crop: str | None) -> dict:
    if crop is None:
        return video
    w, h, x, y = crop_values(crop)
    if x + w > video["width"] or y + h > video["height"]:
        raise EncodeError("Crop rectangle exceeds source dimensions")
    return {**video, "width": w, "height": h}

def detect_crop(path, video, duration, ffmpeg):
    """Find the smallest crop rectangle enclosing every sampled picture area."""
    if not duration or duration < 3:
        raise EncodeError("Automatic crop requires a video with known duration >= 3 seconds; specify --crop manually")
    results = []
    for fraction in (0.15, 0.35, 0.55, 0.75, 0.9):
        seek = max(0, min(duration - 2, duration * fraction))
        log = captured([ffmpeg, "-hide_banner", "-nostdin", "-ss", str(seek), "-i", str(path),
                        "-map", "0:v:0", "-an", "-sn", "-vf", "cropdetect=limit=0.094117647:round=2:reset=0",
                        "-t", "2", "-f", "null", "-"], timeout=120)
        found = re.findall(r"crop=(\d+:\d+:\d+:\d+)", log)
        if not found:
            raise EncodeError("Crop detection did not produce a rectangle; use a manual crop")
        results.append(Counter(found[-12:]).most_common(1)[0][0])
    # Keep every sampled picture area rather than choosing the majority crop.
    # A scene with a wider/taller active area must not be cropped to match the
    # other scenes. Validate each rectangle before calculating its envelope.
    rectangles = []
    for result in results:
        cropped_video(video, result)
        rectangles.append(crop_values(result))
    left = min(x for _, _, x, _ in rectangles)
    top = min(y for _, _, _, y in rectangles)
    right = max(x + w for w, _, x, _ in rectangles)
    bottom = max(y + h for _, h, _, y in rectangles)
    crop = f"{right - left}:{bottom - top}:{left}:{top}"
    cropped_video(video, crop)
    if len(set(results)) != 1:
        print("Automatic crop samples differ (" + ", ".join(results)
              + "); using enclosing crop " + crop, flush=True)
    return crop
