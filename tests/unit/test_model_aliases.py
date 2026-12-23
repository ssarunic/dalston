"""Short model names (M108)."""

from __future__ import annotations

import pytest

from dalston.catalog.aliases import (
    RESERVED_NAMES,
    TIER_ALIASES,
    alias_errors,
    aliases_for,
    resolve_alias,
    short_name,
    suggest,
)
from dalston.gateway.services.model_registry import ModelNotFoundError
from dalston.gateway.services.model_yaml_loader import ModelYAMLEntry, load_model_yamls
from dalston.orchestrator.lite_models import (
    LiteModelNotAvailableError,
    resolve_lite_transcribe_model,
)


def _entry(model_id: str, aliases: list[str], stage: str = "transcribe"):
    return ModelYAMLEntry(
        id=model_id,
        engine_id="faster-whisper",
        loaded_model_id=model_id,
        name=model_id,
        stage=stage,
        aliases=aliases,
    )


def _with_tiers(*entries: ModelYAMLEntry) -> list[ModelYAMLEntry]:
    return [*entries, _entry("org/tiers", ["tier-model", *TIER_ALIASES])]


class TestCatalog:
    def test_catalog_passes_the_naming_rules(self) -> None:
        assert alias_errors(load_model_yamls()) == []

    def test_every_model_has_a_short_name(self) -> None:
        for entry in load_model_yamls():
            assert short_name(entry.id), entry.id

    def test_tiers_point_at_cpu_capable_transcribe_models(self) -> None:
        by_id = {entry.id: entry for entry in load_model_yamls()}
        for tier in TIER_ALIASES:
            entry = by_id[resolve_alias(tier)]
            assert entry.stage == "transcribe"
            assert entry.supports_cpu, f"{tier} must run on the local CPU server"

    def test_turbo_is_in_the_catalog(self) -> None:
        assert (
            resolve_alias("whisper-turbo")
            == "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
        )


class TestRules:
    def test_valid_catalog_has_no_errors(self) -> None:
        assert alias_errors(_with_tiers(_entry("org/a", ["whisper-base"]))) == []

    @pytest.mark.parametrize("alias", ["Whisper", "a/b", "ab", "has space", "x" * 41])
    def test_pattern_is_enforced(self, alias: str) -> None:
        errors = alias_errors(_with_tiers(_entry("org/a", [alias])))
        assert any("must be 3-40 characters" in error for error in errors)

    def test_reserved_names_are_refused(self) -> None:
        assert "whisper-1" in RESERVED_NAMES
        errors = alias_errors(_with_tiers(_entry("org/a", ["whisper-1"])))
        assert any("reserved" in error for error in errors)

    def test_alias_cannot_equal_a_model_id(self) -> None:
        errors = alias_errors(
            _with_tiers(_entry("plain-id", ["name-a"]), _entry("org/b", ["plain-id"]))
        )
        assert any("also a model id" in error for error in errors)

    def test_alias_must_be_unique(self) -> None:
        errors = alias_errors(
            _with_tiers(_entry("org/a", ["same"]), _entry("org/b", ["same"]))
        )
        assert any("already used by org/a" in error for error in errors)

    def test_model_without_alias_is_an_error(self) -> None:
        errors = alias_errors(_with_tiers(_entry("org/a", [])))
        assert any("no aliases" in error for error in errors)

    def test_missing_tier_is_an_error(self) -> None:
        errors = alias_errors([_entry("org/a", ["name-a", "fast", "balanced"])])
        assert any("'accurate' is not assigned" in error for error in errors)

    def test_tier_must_be_a_transcribe_model(self) -> None:
        errors = alias_errors(
            [
                _entry("org/a", ["name-a", "fast", "balanced"]),
                _entry("org/d", ["name-d", "accurate"], stage="diarize"),
            ]
        )
        assert any("must be on a transcribe model" in error for error in errors)


class TestResolution:
    def test_alias_resolves_to_canonical_id(self) -> None:
        assert resolve_alias("whisper-large-v3") == "Systran/faster-whisper-large-v3"

    def test_resolution_ignores_case_and_whitespace(self) -> None:
        assert resolve_alias("  Whisper-Base ") == "Systran/faster-whisper-base"

    @pytest.mark.parametrize(
        "name", ["Systran/faster-whisper-base", "someone/their-model", "whisper-1"]
    )
    def test_other_names_pass_through(self, name: str) -> None:
        assert resolve_alias(name) == name

    def test_tier_names_are_listed_after_the_short_name(self) -> None:
        assert aliases_for("Systran/faster-whisper-base") == ["whisper-base", "fast"]
        assert aliases_for("not/in-catalog") == []

    def test_suggestions_for_a_typo(self) -> None:
        assert suggest("whisper-turbp")[0] == "whisper-turbo"
        assert suggest("zzzzzz") == []

    def test_not_found_error_carries_suggestions(self) -> None:
        error = ModelNotFoundError("whisper-turbp")
        assert "whisper-turbo" in error.suggestions
        assert "Did you mean: whisper-turbo" in error.describe("No {model_id}.")


class TestLiteResolution:
    def _resolve(self, name: str | None) -> str:
        return resolve_lite_transcribe_model(
            name, default="Systran/faster-whisper-base", engine_id="faster-whisper"
        )

    def test_short_name(self) -> None:
        assert self._resolve("whisper-tiny") == "Systran/faster-whisper-tiny"

    def test_tier(self) -> None:
        assert self._resolve("fast") == "Systran/faster-whisper-base"

    def test_alias_of_another_engine_is_refused_by_name(self) -> None:
        with pytest.raises(LiteModelNotAvailableError, match="'nemo' engine"):
            self._resolve("parakeet-v3")

    def test_typo_gets_a_suggestion(self) -> None:
        with pytest.raises(LiteModelNotAvailableError, match="whisper-tiny"):
            self._resolve("whisper-tinny")


class TestCustomCatalog:
    """A catalog supplied through DALSTON_MODELS_DIR is not held to the rules."""

    def _write(self, directory, name: str, model_id: str, aliases: list[str]) -> None:
        import yaml

        (directory / name).write_text(
            yaml.safe_dump(
                {
                    "schema_version": "1.1",
                    "id": model_id,
                    "aliases": aliases,
                    "engine_id": "faster-whisper",
                    "loaded_model_id": "base",
                    "name": model_id,
                    "stage": "transcribe",
                }
            )
        )

    def test_catalog_without_aliases_or_tiers_loads(self, tmp_path) -> None:
        self._write(tmp_path, "a.yaml", "org/only-model", [])
        entries = load_model_yamls(tmp_path)
        assert [entry.id for entry in entries] == ["org/only-model"]

    def test_conflicting_aliases_are_ignored(self, tmp_path, monkeypatch) -> None:
        from dalston.catalog import aliases
        from dalston.gateway.services import model_yaml_loader

        self._write(tmp_path, "a.yaml", "org/a", ["mine", "whisper-1", "plain-id"])
        self._write(tmp_path, "b.yaml", "plain-id", ["mine", "other"])
        monkeypatch.setattr(model_yaml_loader, "DEFAULT_MODELS_DIR", tmp_path)
        aliases._index.cache_clear()
        try:
            assert resolve_alias("mine") == "org/a"
            assert resolve_alias("other") == "plain-id"
            assert resolve_alias("whisper-1") == "whisper-1"
            assert resolve_alias("plain-id") == "plain-id"
            assert aliases_for("org/a") == ["mine"]
        finally:
            aliases._index.cache_clear()


class TestLocalSnapshotRemoval:
    def test_removes_the_cached_repository(self, tmp_path) -> None:
        from dalston.gateway.services.model_registry import _remove_local_snapshot

        repo = tmp_path / "hub" / "models--org--name"
        snapshot = repo / "snapshots" / "abc123"
        snapshot.mkdir(parents=True)
        (repo / "blobs").mkdir()
        (repo / "blobs" / "weights").write_bytes(b"x")

        assert _remove_local_snapshot(snapshot) is True
        assert not repo.exists()
        assert (tmp_path / "hub").exists()

    def test_leaves_other_paths_alone(self, tmp_path) -> None:
        from dalston.gateway.services.model_registry import _remove_local_snapshot

        other = tmp_path / "somewhere" / "else" / "model"
        other.mkdir(parents=True)
        assert _remove_local_snapshot(other) is False
        assert other.exists()


class TestLocalCacheScan:
    def test_missing_cache_is_empty(self, tmp_path) -> None:
        from dalston.gateway.services.model_registry import _scan_local_cache

        assert _scan_local_cache(tmp_path / "nope") == {}

    def test_finds_cached_model_repositories(self, tmp_path) -> None:
        from dalston.gateway.services.model_registry import _scan_local_cache

        repo = tmp_path / "models--org--name"
        (repo / "blobs").mkdir(parents=True)
        (repo / "blobs" / "abc").write_bytes(b"12345")
        snapshot = repo / "snapshots" / "rev1"
        snapshot.mkdir(parents=True)
        (snapshot / "model.bin").symlink_to(repo / "blobs" / "abc")
        (repo / "refs").mkdir()
        (repo / "refs" / "main").write_text("rev1")

        found = _scan_local_cache(tmp_path)
        assert found == {"org/name": (str(snapshot), 5)}

    def test_interrupted_download_is_not_a_model(self, tmp_path) -> None:
        from dalston.gateway.services.model_registry import _scan_local_cache

        repo = tmp_path / "models--org--name"
        (repo / "blobs").mkdir(parents=True)
        (repo / "blobs" / "abc").write_bytes(b"12345")
        (repo / "blobs" / "def.incomplete").write_bytes(b"12")
        snapshot = repo / "snapshots" / "rev1"
        snapshot.mkdir(parents=True)
        (snapshot / "config.json").symlink_to(repo / "blobs" / "abc")

        assert _scan_local_cache(tmp_path) == {}

    def test_empty_snapshot_is_not_a_model(self, tmp_path) -> None:
        from dalston.gateway.services.model_registry import _scan_local_cache

        (tmp_path / "models--org--name" / "snapshots" / "rev1").mkdir(parents=True)
        assert _scan_local_cache(tmp_path) == {}


class TestLiteRegistrySeeding:
    async def test_concurrent_first_requests_wait_for_the_seed(
        self, monkeypatch
    ) -> None:
        import asyncio
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from dalston.gateway import dependencies
        from dalston.gateway.services import model_registry

        events: list[str] = []

        async def slow_seed(self, session):
            events.append("seed-start")
            await asyncio.sleep(0.05)
            events.append("seed-done")

        @asynccontextmanager
        async def fake_session():
            yield object()

        monkeypatch.setattr(
            model_registry.ModelRegistryService, "seed_from_yamls", slow_seed
        )
        monkeypatch.setattr(dependencies, "async_session", fake_session)
        monkeypatch.setattr(
            dependencies, "_get_settings", lambda: SimpleNamespace(runtime_mode="lite")
        )
        monkeypatch.setattr(dependencies, "_lite_registry_seeded", False)
        monkeypatch.setattr(dependencies, "_lite_registry_seed_lock", asyncio.Lock())

        async def request(name: str) -> None:
            await dependencies._seed_lite_registry_once()
            events.append(name)

        await asyncio.gather(request("first"), request("second"))

        assert events[:2] == ["seed-start", "seed-done"]
        assert sorted(events[2:]) == ["first", "second"]

    async def test_failed_seed_is_retried(self, monkeypatch) -> None:
        import asyncio
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from dalston.gateway import dependencies
        from dalston.gateway.services import model_registry

        attempts: list[int] = []

        async def flaky_seed(self, session):
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("database is locked")

        @asynccontextmanager
        async def fake_session():
            yield object()

        monkeypatch.setattr(
            model_registry.ModelRegistryService, "seed_from_yamls", flaky_seed
        )
        monkeypatch.setattr(dependencies, "async_session", fake_session)
        monkeypatch.setattr(
            dependencies, "_get_settings", lambda: SimpleNamespace(runtime_mode="lite")
        )
        monkeypatch.setattr(dependencies, "_lite_registry_seeded", False)
        monkeypatch.setattr(dependencies, "_lite_registry_seed_lock", asyncio.Lock())

        await dependencies._seed_lite_registry_once()
        assert dependencies._lite_registry_seeded is False
        await dependencies._seed_lite_registry_once()
        assert dependencies._lite_registry_seeded is True
        await dependencies._seed_lite_registry_once()
        assert len(attempts) == 2
