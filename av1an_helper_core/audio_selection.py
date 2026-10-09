"""Batch-local audio identities and deterministic, subprocess-free matching."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .media import LANGUAGE_ALIASES, selected_audio, streams
from .models import Config, EncodeError


def normalize_title(title: str | None) -> str:
    return " ".join((title or "").split()).casefold()


def normalize_language(language: str | None) -> str:
    language = (language or "und").strip().lower() or "und"
    return LANGUAGE_ALIASES.get(language, language)


@dataclass(frozen=True)
class AudioTrackIdentity:
    title: str | None
    language: str | None

    @classmethod
    def from_track(cls, track: dict[str, Any]) -> AudioTrackIdentity:
        tags = track.get("tags", {})
        title = tags.get("title")
        if not normalize_title(title):
            title = tags.get("handler_name")
        return cls(title if normalize_title(title) else None, tags.get("language"))

    @property
    def normalized_title(self) -> str:
        return normalize_title(self.title)

    @property
    def normalized_language(self) -> str:
        return normalize_language(self.language)

    def describe(self) -> str:
        return f"title={self.title!r}, language={self.language or 'und'!r}"


@dataclass(frozen=True)
class AudioTrackStructure:
    title: str
    language: str
    codec: str | None
    channels: int | None
    layout: str | None
    sample_rate: str | None
    default: bool
    forced: bool


def audio_structure(info: dict[str, Any]) -> tuple[AudioTrackStructure, ...]:
    result = []
    for track in streams(info, "audio"):
        identity = AudioTrackIdentity.from_track(track)
        flags = track.get("disposition", {})
        result.append(AudioTrackStructure(
            identity.normalized_title, identity.normalized_language,
            track.get("codec_name"), track.get("channels"), track.get("channel_layout"),
            track.get("sample_rate"), bool(flags.get("default")), bool(flags.get("forced"))))
    return tuple(result)


@dataclass(frozen=True)
class AudioSelectionReference:
    source: Path
    indices: tuple[int, ...]
    selected: tuple[AudioTrackIdentity, ...]
    structure: tuple[AudioTrackStructure, ...]


@dataclass(frozen=True)
class AudioSelectionResolution:
    indices: tuple[int, ...]
    structure_changed: bool
    reasons: tuple[str, ...]


@dataclass
class AudioSelectionContext:
    """Owned by one run_plan call; the reference is set after input validation."""
    reference: AudioSelectionReference | None = None


def capture_reference(config: Config, info: dict[str, Any]) -> AudioSelectionReference:
    if not config.audio_tracks:
        raise EncodeError("Dynamic audio selection requires nonempty numeric audio indices")
    selected = tuple(AudioTrackIdentity.from_track(track) for _, track in selected_audio(info, config))
    return AudioSelectionReference(config.input, config.audio_tracks, selected, audio_structure(info))


def resolve_selection(info: dict[str, Any], reference: AudioSelectionReference) -> AudioSelectionResolution:
    if audio_structure(info) == reference.structure:
        return AudioSelectionResolution(reference.indices, False, ())

    tracks = tuple(AudioTrackIdentity.from_track(track) for track in streams(info, "audio"))
    indices: list[int] = []
    seen: set[int] = set()
    reasons = []
    for original_index, selected in zip(reference.indices, reference.selected):
        title, language = selected.normalized_title, selected.normalized_language
        matches = [index for index, track in enumerate(tracks)
                   if title and track.normalized_title == title
                   and (language == "und" or track.normalized_language == language)]
        description = f"Reference audio {original_index} ({selected.describe()})"
        if len(matches) == 1:
            kept = matches
            reasons.append(f"{description}: title match -> audio {kept[0]}")
        else:
            reason = "missing title" if not title else "title not found" if not matches else "ambiguous title"
            kept = [index for index, track in enumerate(tracks)
                    if language != "und" and track.normalized_language == language]
            if not kept:
                failure = "no usable recorded language" if language == "und" else f"no tracks in recorded language {language!r}"
                raise EncodeError(f"Audio structure changed relative to {reference.source}; "
                                  f"cannot resolve {description}: {reason}; {failure}")
            reasons.append(f"{description}: {reason}; language fallback {language!r} "
                           f"-> audio {','.join(map(str, kept))}")
        for index in kept:
            if index not in seen:
                seen.add(index)
                indices.append(index)
    return AudioSelectionResolution(tuple(indices), True, tuple(reasons))
