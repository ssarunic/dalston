"""Model resolution for the lite transcribe stage.

Distributed mode resolves a requested model through the registry and the
engine selector. Lite mode runs one local transcribe engine, so resolution is
a catalog lookup: registry ID -> the identifier that engine loads.
"""

from __future__ import annotations

from functools import lru_cache

from dalston.catalog.aliases import resolve_alias, suggest
from dalston.gateway.services.model_yaml_loader import ModelYAMLEntry, load_model_yamls
from dalston.orchestrator.lite_messages import LiteMsg

# Engine bound to the lite transcribe stage when the real backend is enabled.
LITE_TRANSCRIBE_ENGINE_ID = "faster-whisper"


class LiteModelNotAvailableError(Exception):
    """Requested model cannot run on the lite transcribe engine."""

    def __init__(self, model_id: str, reason: str) -> None:
        super().__init__(reason)
        self.model_id = model_id

    def to_dict(self) -> dict[str, str]:
        return {
            "error": LiteMsg.ERR_CODE_MODEL_NOT_AVAILABLE,
            "model": self.model_id,
            "message": str(self),
        }


@lru_cache(maxsize=1)
def _catalog_by_id() -> dict[str, ModelYAMLEntry]:
    try:
        return {entry.id: entry for entry in load_model_yamls()}
    except FileNotFoundError:
        # No bundled catalog (e.g. an install without the models directory).
        # Hugging Face repo IDs still resolve by pass-through below.
        return {}


def resolve_lite_transcribe_model(
    requested: str | None,
    *,
    default: str,
    engine_id: str,
) -> str:
    """Return the model identifier to hand to the lite transcribe engine.

    Args:
        requested: Model from the request, or None/"auto" for the default.
        default: Server default model (``settings.default_model``).
        engine_id: Engine bound to the lite transcribe stage.

    Raises:
        LiteModelNotAvailableError: The model belongs to another engine, or is
            neither a catalog ID nor a Hugging Face repository ID.
    """
    model_id = (requested or "").strip()
    # An engine ID instead of a model (OpenAI-compatible fallback) means
    # "that engine's default model".
    if not model_id or model_id.lower() == "auto" or model_id == engine_id:
        model_id = default
    model_id = resolve_alias(model_id)

    entry = _catalog_by_id().get(model_id)
    if entry is not None:
        if entry.engine_id != engine_id:
            raise LiteModelNotAvailableError(
                model_id,
                LiteMsg.MODEL_WRONG_ENGINE.format(
                    model=model_id,
                    model_engine=entry.engine_id,
                    engine=engine_id,
                ),
            )
        # Same rule as distributed mode: transcribe engines load by source ID.
        return entry.source or entry.id

    if "/" in model_id:
        # Not in the catalog but shaped like a Hugging Face repo ID: let the
        # engine fetch it. A wrong ID fails at download with a clear message.
        return model_id

    message = LiteMsg.MODEL_UNKNOWN.format(model=model_id)
    close = suggest(model_id)
    if close:
        message += f" Did you mean: {', '.join(close)}?"
    raise LiteModelNotAvailableError(model_id, message)
