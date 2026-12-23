"""Turn transcripts into compact text for a model's context window."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from dalston_sdk.types import Segment, Transcript

#: A paragraph without a speaker change is closed at about this many characters,
#: so long monologues still have boundaries to truncate at.
PARAGRAPH_CHARS = 800


@dataclass(frozen=True)
class Block:
    """A piece of output and the index of the first segment it covers."""

    first_segment: int
    text: str


def timestamp(seconds: float) -> str:
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def paragraph_blocks(segments: Sequence[Segment], offset: int = 0) -> list[Block]:
    """Speaker-labelled paragraphs: a new one on each change of speaker."""
    blocks: list[Block] = []
    speaker: str | None = None
    first = offset
    parts: list[str] = []

    def close() -> None:
        if not parts:
            return
        body = " ".join(parts)
        blocks.append(Block(first, f"{speaker}: {body}" if speaker else body))

    for index, segment in enumerate(segments, start=offset):
        text = segment.text.strip()
        if not text:
            continue
        too_long = sum(len(p) + 1 for p in parts) + len(text) > PARAGRAPH_CHARS
        if parts and (segment.speaker_id != speaker or too_long):
            close()
            parts = []
        if not parts:
            first = index
            speaker = segment.speaker_id
        parts.append(text)
    close()
    return blocks


def segment_blocks(segments: Sequence[Segment], offset: int = 0) -> list[Block]:
    """One line per segment, with times and the speaker when known."""
    blocks = []
    for index, segment in enumerate(segments, start=offset):
        who = f" {segment.speaker_id}:" if segment.speaker_id else ""
        span = f"[{timestamp(segment.start)}-{timestamp(segment.end)}]"
        blocks.append(Block(index, f"{span}{who} {segment.text.strip()}"))
    return blocks


def _srt_time(seconds: float) -> str:
    millis = int(round(seconds * 1000))
    hours, rest = divmod(millis, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def srt_blocks(segments: Sequence[Segment], offset: int = 0) -> list[Block]:
    """One SubRip cue per segment."""
    blocks = []
    for index, segment in enumerate(segments, start=offset):
        who = f"{segment.speaker_id}: " if segment.speaker_id else ""
        blocks.append(
            Block(
                index,
                f"{index + 1}\n{_srt_time(segment.start)} --> "
                f"{_srt_time(segment.end)}\n{who}{segment.text.strip()}",
            )
        )
    return blocks


def fit(blocks: Sequence[Block], max_chars: int, separator: str) -> tuple[str, int]:
    """Join as many whole blocks as fit in ``max_chars``.

    Returns the text and the number of blocks used. At least one block is
    always returned, so a caller paging through a transcript makes progress.
    """
    used = 0
    size = 0
    for block in blocks:
        cost = len(block.text) + (len(separator) if used else 0)
        if used and size + cost > max_chars:
            break
        size += cost
        used += 1
    return separator.join(b.text for b in blocks[:used]), used


def render_transcript(
    transcript: Transcript,
    *,
    job_id: str,
    output: str,
    max_chars: int,
) -> str:
    """Whole transcript as ``text``, ``segments`` or ``srt``, cut to the budget."""
    segments = transcript.segments or []
    if not segments:
        text = transcript.text.strip()
        if len(text) <= max_chars:
            return text
        return (
            f"{text[:max_chars]}\n\n[Truncated: {len(text)} characters in total, "
            f"{max_chars} shown. This transcript has no segments to page through.]"
        )

    if output == "segments":
        blocks, separator = segment_blocks(segments), "\n"
    elif output == "srt":
        blocks, separator = srt_blocks(segments), "\n\n"
    else:
        blocks, separator = paragraph_blocks(segments), "\n\n"

    text, used = fit(blocks, max_chars, separator)
    if used == len(blocks):
        return text

    next_segment = blocks[used].first_segment
    total_chars = sum(len(b.text) for b in blocks) + len(separator) * (len(blocks) - 1)
    return (
        f"{text}\n\n[Truncated at a segment boundary: {len(text)} of about "
        f"{total_chars} characters shown, segments 0-{next_segment - 1} of "
        f'{len(segments)}. For the rest call get_transcript(job_id="{job_id}", '
        f"offset={next_segment}).]"
    )
