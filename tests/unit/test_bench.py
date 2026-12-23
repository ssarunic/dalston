"""Benchmark harness (M110): scoring, datasets, runner and report."""

from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

pytest.importorskip("dalston_cli")

from dalston_cli.bench import datasets, report  # noqa: E402
from dalston_cli.bench.runner import BenchmarkError, run_model  # noqa: E402
from dalston_cli.bench.wer import Errors, count_errors, normalize, score  # noqa: E402
from dalston_sdk.types import JobStatus  # noqa: E402


class TestNormalize:
    def test_case_and_punctuation(self) -> None:
        assert normalize("Hello, World! It's 5 o'clock.") == [
            "hello",
            "world",
            "it's",
            "5",
            "o'clock",
        ]

    def test_abbreviations_match_spelled_out_references(self) -> None:
        assert normalize("Mr. Quilter & Mrs. Smith, Dr. Jones") == normalize(
            "MISTER QUILTER AND MISSUS SMITH DOCTOR JONES"
        )

    def test_hyphens_split_and_accents_fold(self) -> None:
        assert normalize("well-known café") == ["well", "known", "cafe"]

    def test_quotes_are_not_words(self) -> None:
        assert normalize("'Yes,' she said.") == ["yes", "she", "said"]

    def test_empty(self) -> None:
        assert normalize("  ... ") == []

    def test_other_scripts_keep_their_words(self) -> None:
        assert normalize("Привет, мир!") == ["привет", "мир"]
        assert normalize("Γειά σου Κόσμε") == ["γειά", "σου", "κόσμε"]
        # Combining vowel signs are part of the word, not accents to strip.
        assert normalize("नमस्ते दुनिया।") == ["नमस्ते", "दुनिया"]
        assert normalize("краткий") != normalize("краткии")

    def test_wrong_text_in_another_script_is_not_a_perfect_score(self) -> None:
        errors = score("привет мир", "совсем другой текст")
        assert errors.reference_words == 2 and errors.wer >= 1.0


class TestCountErrors:
    def test_identical(self) -> None:
        assert score("the cat sat", "The cat sat.") == Errors(0, 0, 0, 3)

    def test_substitution(self) -> None:
        assert count_errors(["a", "b", "c"], ["a", "x", "c"]) == Errors(1, 0, 0, 3)

    def test_deletion(self) -> None:
        assert count_errors(["a", "b", "c"], ["a", "c"]) == Errors(0, 1, 0, 3)

    def test_insertion(self) -> None:
        assert count_errors(["a", "c"], ["a", "b", "c"]) == Errors(0, 0, 1, 2)

    def test_empty_hypothesis_is_all_deletions(self) -> None:
        errors = count_errors(["a", "b"], [])
        assert errors == Errors(0, 2, 0, 2) and errors.wer == 1.0

    def test_empty_reference(self) -> None:
        errors = count_errors([], ["a"])
        assert errors.insertions == 1 and errors.wer == 0.0

    def test_wer_can_exceed_one(self) -> None:
        assert count_errors(["a"], ["x", "y", "z"]).wer == 3.0

    def test_totals_add_across_utterances(self) -> None:
        total = score("one two three four", "one two three") + score("five", "nine")
        assert total == Errors(1, 1, 0, 5)
        assert total.wer == pytest.approx(0.4)

    def test_total_is_the_minimum_edit_distance(self) -> None:
        errors = count_errors(
            "the quick brown fox jumps".split(), "a quick fox jumped over".split()
        )
        assert errors.total == 4


class TestDatasets:
    def _manifest(self, tmp_path, rows) -> object:
        for row in rows:
            (tmp_path / row["audio"]).write_bytes(b"x")
        path = tmp_path / "set.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        return path

    def test_manifest_is_sorted_and_limited(self, tmp_path) -> None:
        path = self._manifest(
            tmp_path,
            [
                {"id": "b", "audio": "b.wav", "text": "second"},
                {"id": "a", "audio": "a.wav", "text": "first"},
                {"id": "c", "audio": "c.wav", "text": "third"},
            ],
        )
        samples = datasets.load_manifest(path, limit=2)
        assert [s.id for s in samples] == ["a", "b"]
        assert samples[0].audio == tmp_path / "a.wav"
        assert len(datasets.load_manifest(path)) == 3

    def test_missing_audio_names_the_line(self, tmp_path) -> None:
        path = tmp_path / "set.jsonl"
        path.write_text(json.dumps({"audio": "nope.wav", "text": "x"}) + "\n")
        with pytest.raises(datasets.DatasetError, match=r"set\.jsonl:1: no such audio"):
            datasets.load_manifest(path)

    def test_bad_line(self, tmp_path) -> None:
        path = tmp_path / "set.jsonl"
        path.write_text('{"audio": "a.wav"}\n')
        with pytest.raises(datasets.DatasetError, match="'audio' and 'text'"):
            datasets.load_manifest(path)

    def test_unknown_dataset_lists_known_ones(self) -> None:
        with pytest.raises(datasets.DatasetError, match="librispeech-test-clean"):
            datasets.prepare("nope")

    def test_prepared_dataset_is_read_from_cache(self, tmp_path) -> None:
        target = tmp_path / "librispeech-dummy"
        (target / "audio").mkdir(parents=True)
        (target / "audio" / "u1.flac").write_bytes(b"x")
        (target / "index.jsonl").write_text(
            json.dumps({"id": "u1", "audio": "audio/u1.flac", "text": "HELLO"}) + "\n"
        )
        samples = datasets.prepare("librispeech-dummy", cache_dir=tmp_path)
        assert samples[0].reference == "HELLO"


class _FakeClient:
    def __init__(self, texts: dict[str, str], duration: float = 10.0) -> None:
        self.texts = texts
        self.duration = duration
        self.calls: list[str] = []

    def transcribe(self, file, model, language, timestamps_granularity):
        self.calls.append(file.stem)
        text = self.texts.get(file.stem)
        return SimpleNamespace(
            id=uuid4(),
            status=JobStatus.COMPLETED if text is not None else JobStatus.FAILED,
            error=None if text is not None else "decode error",
            transcript=SimpleNamespace(text=text) if text is not None else None,
            model="org/canonical",
            audio_duration_seconds=self.duration,
        )


def _samples(tmp_path, references: dict[str, str]) -> list[datasets.Sample]:
    out = []
    for name, reference in references.items():
        audio = tmp_path / f"{name}.wav"
        audio.write_bytes(b"x")
        out.append(datasets.Sample(name, audio, reference))
    return out


class TestRunner:
    def test_scores_and_reports_canonical_model(self, tmp_path) -> None:
        samples = _samples(tmp_path, {"a": "ONE TWO THREE", "b": "FOUR FIVE"})
        client = _FakeClient({"a": "One, two, three.", "b": "Four nine."})
        result = run_model(client, "short-name", samples).as_dict()

        assert result["model"] == "org/canonical"
        assert result["requested_model"] == "short-name"
        assert result["samples"] == 2
        assert result["wer"] == pytest.approx(0.2)
        assert result["audio_seconds"] == 20.0
        assert 0 <= result["rtf"] < 0.1
        assert result["normalizer"] == "basic-en-v1"

    def test_first_sample_is_warmed_up_and_not_counted_twice(self, tmp_path) -> None:
        samples = _samples(tmp_path, {"a": "ONE", "b": "TWO"})
        client = _FakeClient({"a": "one", "b": "two"})
        result = run_model(client, "m", samples)
        assert client.calls == ["a", "a", "b"]
        assert result.samples == 2

    def test_failed_transcription_invalidates_the_run(self, tmp_path) -> None:
        samples = _samples(tmp_path, {"a": "ONE", "b": "TWO"})
        client = _FakeClient({"a": "one"})
        with pytest.raises(BenchmarkError, match="b: transcription failed: decode"):
            run_model(client, "m", samples)

    def test_reference_without_words_is_an_error(self, tmp_path) -> None:
        samples = _samples(tmp_path, {"a": "... !!!"})
        with pytest.raises(BenchmarkError, match="no words after normalisation"):
            run_model(_FakeClient({"a": "anything at all"}), "m", samples)

    def test_missing_duration_is_an_error(self, tmp_path) -> None:
        samples = _samples(tmp_path, {"a": "ONE"})
        with pytest.raises(BenchmarkError, match="audio duration"):
            run_model(_FakeClient({"a": "one"}, duration=0.0), "m", samples)


def _result(model: str, wer: float, rtf: float, label: str = "box") -> dict:
    return {
        "schema": 1,
        "model": model,
        "short_name": model.split("/")[-1],
        "wer": wer,
        "rtf": rtf,
        "samples": 200,
        "audio_seconds": 1500.0,
        "dataset": {"name": "librispeech-test-clean"},
        "label": label,
        "device": "cpu",
        "hardware": {
            "cpu": "Test CPU",
            "cores": 4,
            "ram_gb": 16.0,
            "os": "Linux x86_64",
        },
        "date": "2026-01-01",
    }


class TestReport:
    def test_table_is_grouped_and_sorted_by_accuracy(self) -> None:
        table = report.render_table(
            [
                _result("org/small", 0.05, 0.5),
                _result("org/large", 0.02, 2.0),
                _result("org/gpu", 0.03, 0.01, label="gpu-box"),
            ]
        )
        assert table.index("on box (cpu)") < table.index("on gpu-box (cpu)")
        assert table.index("org/large") < table.index("org/small")
        assert (
            "| `org/large` | `large` | 2.00% | 2.000 | 0.5x | 200 | 25.0 min |" in table
        )
        assert "Test CPU, 4 cores, 16.0 GB RAM, Linux x86_64. Device: cpu." in table

    def test_no_results(self) -> None:
        assert report.render_table([]) == "_No results yet._"

    def test_result_files_round_trip(self, tmp_path) -> None:
        path = report.write_result(tmp_path, _result("Org/Model.v3", 0.1, 1.0))
        assert path.name == "org-model-v3--librispeech-test-clean--box--cpu.json"
        assert report.load_results(tmp_path)[0]["model"] == "Org/Model.v3"

    def test_devices_on_one_machine_are_kept_apart(self, tmp_path) -> None:
        cpu = _result("org/model", 0.05, 0.5)
        gpu = _result("org/model", 0.05, 0.02) | {"device": "cuda"}
        assert report.write_result(tmp_path, cpu) != report.write_result(tmp_path, gpu)
        assert len(report.load_results(tmp_path)) == 2

        table = report.render_table([cpu, gpu])
        cpu_part, gpu_part = table.split("### ")[1:]
        assert cpu_part.startswith("librispeech-test-clean on box (cpu)")
        assert "Device: cpu." in cpu_part and "| 0.500 |" in cpu_part
        assert gpu_part.startswith("librispeech-test-clean on box (cuda)")
        assert "Device: cuda." in gpu_part and "| 0.020 |" in gpu_part

    def test_update_page_replaces_only_the_generated_block(self, tmp_path) -> None:
        page = tmp_path / "README.md"
        page.write_text(
            f"# Title\n\n{report.TABLE_BEGIN}\nold\n{report.TABLE_END}\n\nFooter\n"
        )
        assert report.update_page(page, "NEW TABLE") is True
        text = page.read_text()
        assert text.startswith("# Title\n") and text.endswith("\nFooter\n")
        assert "NEW TABLE" in text and "old" not in text
        assert report.update_page(page, "NEW TABLE") is False

    def test_update_page_needs_the_markers(self, tmp_path) -> None:
        page = tmp_path / "README.md"
        page.write_text("# Title\n")
        with pytest.raises(ValueError, match="benchmark-table:begin"):
            report.update_page(page, "x")

    def test_hardware_description_overrides_detected(self) -> None:
        row = _result("org/gpu", 0.03, 0.01) | {
            "hardware": {"description": "A10G 24 GB"}
        }
        assert "A10G 24 GB. Device: cpu." in report.render_table([row])


class TestRunCommandErrors:
    def test_install_hint_keeps_the_extra_name(self, monkeypatch) -> None:
        """Rich must not swallow "[bench]" from the install hint."""
        # main first: the command modules import each other through it.
        from dalston_cli.main import app

        from dalston_cli.commands import bench as bench_command  # isort: skip
        from typer.testing import CliRunner

        def missing_packages(name: str, limit: int):
            raise datasets.DatasetError(
                'Install them with: pip install "dalston-cli[bench]"'
            )

        monkeypatch.setattr(bench_command, "ensure_local_server", lambda server: None)
        monkeypatch.setattr(bench_command.datasets, "prepare", missing_packages)

        result = CliRunner().invoke(
            app, ["bench", "run", "whisper-tiny", "--label", "test"]
        )

        assert result.exit_code == 1
        assert 'pip install "dalston-cli[bench]"' in result.output
