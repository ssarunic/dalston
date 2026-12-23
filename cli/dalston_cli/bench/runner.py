"""Run one model over a dataset through a Dalston server and score it."""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from dalston_sdk import Dalston
from dalston_sdk.types import JobStatus

from dalston_cli.bench.datasets import Sample
from dalston_cli.bench.wer import NORMALIZER, Errors, score

RESULT_SCHEMA = 1


class BenchmarkError(RuntimeError):
    """A transcription failed; the run is not a valid measurement."""


@dataclass
class ModelResult:
    requested_model: str
    model: str
    errors: Errors = field(default_factory=Errors)
    audio_seconds: float = 0.0
    processing_seconds: float = 0.0
    per_sample_rtf: list[float] = field(default_factory=list)
    samples: int = 0

    def as_dict(self) -> dict[str, Any]:
        rtf = sorted(self.per_sample_rtf)
        return {
            "requested_model": self.requested_model,
            "model": self.model,
            "samples": self.samples,
            "audio_seconds": round(self.audio_seconds, 2),
            "processing_seconds": round(self.processing_seconds, 2),
            "wer": round(self.errors.wer, 5),
            "errors": {
                "substitutions": self.errors.substitutions,
                "deletions": self.errors.deletions,
                "insertions": self.errors.insertions,
                "reference_words": self.errors.reference_words,
            },
            # Total processing time over total audio time: what a batch costs.
            "rtf": round(self.processing_seconds / self.audio_seconds, 4)
            if self.audio_seconds
            else None,
            "rtf_median": round(statistics.median(rtf), 4) if rtf else None,
            "rtf_p90": round(rtf[int(0.9 * (len(rtf) - 1))], 4) if rtf else None,
            "normalizer": NORMALIZER,
        }


def _transcribe(client: Dalston, sample: Sample, model: str, language: str):
    job = client.transcribe(
        file=sample.audio,
        model=model,
        language=language,
        timestamps_granularity="segment",
    )
    if job.status not in (JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED):
        job = client.wait_for_completion(job.id, poll_interval=0.2)
    if job.status != JobStatus.COMPLETED or job.transcript is None:
        raise BenchmarkError(
            f"{sample.id}: transcription {job.status.value}: {job.error or 'no detail'}"
        )
    return job


def run_model(
    client: Dalston,
    model: str,
    samples: list[Sample],
    *,
    language: str = "en",
    on_sample: Callable[[int, int], None] | None = None,
) -> ModelResult:
    """Transcribe every sample with ``model``, one at a time, and score it.

    Time is measured around the whole request, as a user of the API sees it:
    upload, queueing, decoding and inference. The first sample is transcribed
    once beforehand and not counted, so model download and load are excluded.
    """
    if not samples:
        raise BenchmarkError("No samples to run")

    warm = _transcribe(client, samples[0], model, language)
    result = ModelResult(requested_model=model, model=warm.model or model)

    for position, sample in enumerate(samples, start=1):
        started = time.perf_counter()
        job = _transcribe(client, sample, model, language)
        elapsed = time.perf_counter() - started

        duration = job.audio_duration_seconds
        if not duration:
            raise BenchmarkError(
                f"{sample.id}: the server did not report the audio duration"
            )
        errors = score(sample.reference, job.transcript.text)
        if errors.reference_words == 0:
            # Nothing to compare against would score as a perfect 0%.
            raise BenchmarkError(
                f"{sample.id}: the reference transcript has no words after "
                "normalisation, so it cannot be scored"
            )
        result.errors += errors
        result.audio_seconds += duration
        result.processing_seconds += elapsed
        result.per_sample_rtf.append(elapsed / duration)
        result.samples += 1
        if on_sample is not None:
            on_sample(position, len(samples))
    return result
