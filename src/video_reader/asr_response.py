# Copied excerpts from whisper-transcriber, MIT; see THIRD_PARTY_NOTICES.md.
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional

class UpstreamError(Exception):
    pass

@dataclass
class TranscriptionResult:
    text: str
    language: Optional[str] = None
    duration: Optional[float] = None
    segments: list[dict] = field(default_factory=list)

    @property
    def has_segments(self) -> bool:
        return len(self.segments) > 0

    @property
    def has_speakers(self) -> bool:
        return any(s.get("speaker") for s in self.segments)


def _parse_response(payload: object) -> TranscriptionResult:
    """Normalize an OpenAI-style transcription response into a result.

    Accepts both ``verbose_json`` (with ``segments``) and plain ``{"text": ...}``.
    Falls back to a raw string body when the endpoint returns ``response_format=text``.
    A diarization-capable endpoint may attach a ``speaker`` label to each segment;
    it is preserved when present and simply absent otherwise.
    """
    if isinstance(payload, str):
        return TranscriptionResult(text=payload.strip())
    if not isinstance(payload, dict):
        raise UpstreamError("Unexpected transcription response shape")

    text = (payload.get("text") or "").strip()
    language = payload.get("language")
    duration = payload.get("duration")
    segments: list[dict] = []
    for seg in payload.get("segments") or []:
        if "start" in seg and "end" in seg:
            entry = {
                "start": float(seg["start"]),
                "end": float(seg["end"]),
                "text": (seg.get("text") or "").strip(),
            }
            speaker = seg.get("speaker")
            if speaker:
                entry["speaker"] = str(speaker)
            segments.append(entry)
    if not text and segments:
        text = " ".join(s["text"] for s in segments).strip()
    return TranscriptionResult(
        text=text,
        language=language,
        duration=float(duration) if duration is not None else None,
        segments=segments,
    )



