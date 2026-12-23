"""Benchmark datasets: fixed sets of audio with reference transcripts."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


class DatasetError(RuntimeError):
    """The dataset could not be prepared."""


@dataclass(frozen=True)
class Sample:
    id: str
    audio: Path
    reference: str


@dataclass(frozen=True)
class DatasetSpec:
    name: str
    description: str
    repo_id: str
    filename: str
    language: str
    license: str
    # Hugging Face serves every dataset as Parquet on this branch.
    revision: str = "refs/convert/parquet"


DATASETS = {
    spec.name: spec
    for spec in (
        DatasetSpec(
            name="librispeech-test-clean",
            description="LibriSpeech test-clean: read English audiobooks, 2,620 utterances, 5.4 hours",
            repo_id="openslr/librispeech_asr",
            filename="clean/test/0000.parquet",
            language="en",
            license="CC BY 4.0",
        ),
        DatasetSpec(
            name="librispeech-dummy",
            description="73 LibriSpeech utterances. For checking the harness, not for publishing numbers",
            repo_id="hf-internal-testing/librispeech_asr_dummy",
            filename="clean/validation/0000.parquet",
            language="en",
            license="CC BY 4.0",
        ),
    )
}


def default_cache_dir() -> Path:
    return Path.home() / ".dalston" / "bench"


def _select(samples: list[Sample], limit: int) -> list[Sample]:
    """The first ``limit`` samples by id, so every run uses the same ones."""
    samples = sorted(samples, key=lambda s: s.id)
    return samples[:limit] if limit > 0 else samples


def load_manifest(path: Path, limit: int = 0) -> list[Sample]:
    """Your own data: JSON lines of ``{"audio": "<path>", "text": "<reference>"}``.

    Audio paths are relative to the manifest file unless absolute.
    """
    samples = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise DatasetError(f"Cannot read manifest {path}: {exc}") from exc
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            audio = Path(row["audio"])
            text = str(row["text"])
        except (ValueError, KeyError, TypeError) as exc:
            raise DatasetError(
                f"{path}:{number}: expected an object with 'audio' and 'text'"
            ) from exc
        if not audio.is_absolute():
            audio = path.parent / audio
        if not audio.is_file():
            raise DatasetError(f"{path}:{number}: no such audio file: {audio}")
        samples.append(Sample(str(row.get("id") or f"{number:06d}"), audio, text))
    if not samples:
        raise DatasetError(f"Manifest {path} has no samples")
    return _select(samples, limit)


def prepare(name: str, limit: int = 0, cache_dir: Path | None = None) -> list[Sample]:
    """Download a named dataset once and return its samples.

    Audio is written to ``cache_dir`` as individual files, because the
    benchmark sends files to the server the way a user would.
    """
    try:
        spec = DATASETS[name]
    except KeyError:
        known = ", ".join(sorted(DATASETS))
        raise DatasetError(f"Unknown dataset '{name}'. Known: {known}") from None

    target = (cache_dir or default_cache_dir()) / spec.name
    index = target / "index.jsonl"
    if not index.is_file():
        _download(spec, target, index)
    return load_manifest(index, limit)


def _download(spec: DatasetSpec, target: Path, index: Path) -> None:
    try:
        import pyarrow.parquet as pq
        from huggingface_hub import hf_hub_download
    except ImportError as exc:
        raise DatasetError(
            "Downloading a benchmark dataset needs extra packages. "
            'Install them with: pip install "dalston-cli[bench]"'
        ) from exc

    try:
        parquet = hf_hub_download(
            spec.repo_id, spec.filename, repo_type="dataset", revision=spec.revision
        )
    except Exception as exc:  # noqa: BLE001 - network, auth, missing file
        raise DatasetError(
            f"Could not download {spec.repo_id} from Hugging Face: {exc}"
        ) from exc

    audio_dir = target / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    table = pq.read_table(parquet, columns=["id", "audio", "text"])
    for row in table.to_pylist():
        audio = row["audio"]
        suffix = Path(audio.get("path") or "x.flac").suffix or ".flac"
        path = audio_dir / f"{row['id']}{suffix}"
        path.write_bytes(audio["bytes"])
        rows.append(
            {"id": row["id"], "audio": f"audio/{path.name}", "text": row["text"]}
        )
    # Written last, so an interrupted download is not mistaken for a full one.
    partial = index.with_suffix(".partial")
    partial.write_text(
        "\n".join(json.dumps(r) for r in sorted(rows, key=lambda r: r["id"])) + "\n",
        encoding="utf-8",
    )
    partial.replace(index)
