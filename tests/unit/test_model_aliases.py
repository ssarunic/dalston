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
