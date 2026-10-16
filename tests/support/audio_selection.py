"""Synthetic audio metadata fixtures."""
from __future__ import annotations
from copy import deepcopy


def audio_track(title="Main", language="eng", **fields):
    track = {"index": 1, "codec_type": "audio", "codec_name": "flac", "channels": 1,
             "channel_layout": "mono", "sample_rate": "48000", "tags": {},
             "disposition": {"default": 0, "forced": 0}}
    if title is not None:
        track["tags"]["title"] = title
    if language is not None:
        track["tags"]["language"] = language
    track.update(fields)
    return track

def probe_info(*tracks):
    return {"streams": [{"index": 0, "codec_type": "video", "codec_name": "ffv1",
                         "width": 192, "height": 112}, *deepcopy(tracks)],
            "format": {"duration": "0.5"}}
