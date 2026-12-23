"""Guards for the lite first-run path (M106).

Each test pins one thing that was broken when the README's first command was
run on a clean machine.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

from dalston.engine_sdk.executors.venv_executor import (
    VenvExecutionError,
    _summarize_stderr,
)
from dalston.engine_sdk.model_storage import ModelSource, MultiSourceModelStorage
from dalston.gateway.services.model_yaml_loader import load_model_yamls
from dalston.orchestrator.lite_capabilities import LiteProfile, check_prerequisites
from dalston.orchestrator.lite_models import (
    LITE_TRANSCRIBE_ENGINE_ID,
    LiteModelNotAvailableError,
    resolve_lite_transcribe_model,
)

DEFAULT = "Systran/faster-whisper-base"


def _resolve(requested: str | None) -> str:
    return resolve_lite_transcribe_model(
        requested, default=DEFAULT, engine_id=LITE_TRANSCRIBE_ENGINE_ID
    )


class TestDefaultModelsExist:
    def test_cli_default_model_is_in_catalog(self) -> None:
        from dalston_cli.bootstrap.settings import DEFAULT_MODEL

        from dalston.catalog.aliases import resolve_alias

        assert resolve_alias(DEFAULT_MODEL) in {
            entry.id for entry in load_model_yamls()
        }

    def test_server_default_model_runs_on_lite_engine(self) -> None:
        from dalston.config import Settings

        default_model = Settings.model_fields["default_model"].default
        entries = {entry.id: entry for entry in load_model_yamls()}
        assert default_model in entries
        assert entries[default_model].engine_id == LITE_TRANSCRIBE_ENGINE_ID


class TestLiteModelResolution:
    @pytest.mark.parametrize("requested", [None, "", "auto", "AUTO", "faster-whisper"])
    def test_no_model_means_server_default(self, requested: str | None) -> None:
        assert _resolve(requested) == DEFAULT

    def test_catalog_id_resolves_to_source(self) -> None:
        assert _resolve("Systran/faster-whisper-tiny") == "Systran/faster-whisper-tiny"

    def test_uncatalogued_hf_repo_passes_through(self) -> None:
        assert _resolve("someone/some-ct2-model") == "someone/some-ct2-model"

    def test_unknown_short_name_is_rejected(self) -> None:
        with pytest.raises(LiteModelNotAvailableError) as exc:
            _resolve("distil-small")
        assert exc.value.to_dict()["error"] == "lite_model_not_available"
        assert "distil-small" in str(exc.value)

    def test_model_for_another_engine_is_rejected(self) -> None:
        other = next(
            entry
            for entry in load_model_yamls()
            if entry.stage == "transcribe"
            and entry.engine_id != LITE_TRANSCRIBE_ENGINE_ID
        )
        with pytest.raises(LiteModelNotAvailableError) as exc:
            _resolve(other.id)
        assert other.engine_id in str(exc.value)


class TestModelSourceDefault:
    def test_lite_mode_defaults_to_hugging_face(self, monkeypatch) -> None:
        monkeypatch.delenv("DALSTON_MODEL_SOURCE", raising=False)
        monkeypatch.delenv("DALSTON_S3_BUCKET", raising=False)
        monkeypatch.setenv("DALSTON_MODE", "lite")
        assert MultiSourceModelStorage.from_env().source == ModelSource.HF

    def test_explicit_source_wins_in_lite_mode(self, monkeypatch) -> None:
        monkeypatch.setenv("DALSTON_MODE", "lite")
        monkeypatch.setenv("DALSTON_MODEL_SOURCE", "auto")
        monkeypatch.delenv("DALSTON_S3_BUCKET", raising=False)
        assert MultiSourceModelStorage.from_env().source == ModelSource.AUTO


class TestPrerequisites:
    def test_real_transcribe_reports_missing_engine_packages(self, monkeypatch) -> None:
        real_import = importlib.import_module

        def fake_import(name: str, *args, **kwargs):
            if name == "faster_whisper":
                raise ImportError(name)
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(importlib, "import_module", fake_import)
        missing = check_prerequisites(LiteProfile.CORE, real_transcribe=True)
        assert "faster_whisper" in missing

    def test_stub_transcribe_needs_no_engine_packages(self) -> None:
        assert check_prerequisites(LiteProfile.CORE) == []


class TestEngineErrorSummary:
    def test_summary_is_last_line_without_prefix(self) -> None:
        stderr = (
            "<frozen runpy>:128: RuntimeWarning: something noisy\n"
            "Unknown fields in TranscriptionRequest config (ignored): ['x']\n"
            "error: No module named 'numpy'\n"
        )
        assert _summarize_stderr(stderr) == "No module named 'numpy'"

    def test_empty_output_has_a_message(self) -> None:
        assert _summarize_stderr("  \n") == "engine process exited without output"

    def test_error_message_excludes_full_stderr(self) -> None:
        exc = VenvExecutionError(
            engine_id="faster-whisper",
            summary="boom",
            stderr="Traceback (most recent call last):\n  secret path\nerror: boom",
        )
        assert "secret path" not in str(exc)
        assert "secret path" in exc.stderr


class TestCliJsonOutput:
    def test_json_output_is_parseable_when_text_is_long(self, capsys) -> None:
        from datetime import UTC, datetime
        from uuid import uuid4

        from dalston_cli.output import output_transcript
        from dalston_sdk import Job, JobStatus, Transcript

        long_text = "word [bracketed] " * 40  # > 80 columns, with markup-like text
        job = Job(
            id=uuid4(),
            status=JobStatus.COMPLETED,
            created_at=datetime.now(UTC),
            transcript=Transcript(text=long_text),
        )
        output_transcript(job, "json", None)
        parsed = json.loads(capsys.readouterr().out)
        assert parsed["text"] == long_text


# ---------------------------------------------------------------------------
# M107: the local server must not depend on a repository checkout
# ---------------------------------------------------------------------------


def test_catalog_is_package_data() -> None:
    import dalston
    from dalston.catalog import MODELS_DIR

    assert Path(dalston.__file__).parent in MODELS_DIR.parents
    assert list(MODELS_DIR.glob("*.yaml"))


def test_lite_transcribe_engine_is_an_importable_module(monkeypatch, tmp_path) -> None:
    """The default engine reference resolves from any working directory."""
    from dalston.config import Settings
    from dalston.engine_sdk.engine_loader import _import_engine_module

    engine_ref = Settings.model_fields["lite_transcribe_engine_ref"].default
    module_name, class_name = engine_ref.split(":")
    assert "/" not in module_name

    monkeypatch.chdir(tmp_path)
    assert hasattr(_import_engine_module(module_name), class_name)


def test_migration_scripts_ship_inside_the_package(monkeypatch, tmp_path) -> None:
    import dalston
    from dalston.db import migrate

    monkeypatch.chdir(tmp_path)
    cfg = migrate._make_alembic_config("sqlite+aiosqlite:///x.db")
    script_location = Path(cfg.get_main_option("script_location"))

    assert Path(dalston.__file__).parent in script_location.parents
    assert (script_location / "env.py").exists()
    assert list((script_location / "versions").glob("*.py"))


def test_api_key_expiry_accepts_naive_timestamps() -> None:
    """SQLite returns naive datetimes; they are read as UTC."""
    from datetime import datetime

    from dalston.gateway.services.auth import _as_utc

    naive = datetime(2099, 12, 31)
    assert _as_utc(naive).tzinfo is not None
    assert _as_utc(naive).replace(tzinfo=None) == naive


def test_published_packages_share_one_version() -> None:
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "check_versions.py")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
