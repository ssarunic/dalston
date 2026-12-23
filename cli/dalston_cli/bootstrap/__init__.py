"""Bootstrap helpers for zero-config CLI flows."""

from dalston_cli.bootstrap.model_manager import (
    ModelBootstrapError,
    ModelEnsureResult,
    ModelStatus,
    ensure_model_ready,
    read_model_status,
    resolve_bootstrap_model,
)
from dalston_cli.bootstrap.preflight import PreflightError, run_preflight
from dalston_cli.bootstrap.server_manager import (
    ServerBootstrapError,
    ServerReadyResult,
    _is_dalston_healthy,
    ensure_local_server_ready,
)
from dalston_cli.bootstrap.settings import BootstrapSettings, load_bootstrap_settings


class LocalServerError(RuntimeError):
    """The local server is not running and could not be started."""

    def __init__(self, message: str, *, missing_local_extra: bool = False) -> None:
        super().__init__(message)
        #: True when the server packages (the ``local`` extra) are not installed.
        self.missing_local_extra = missing_local_extra


def ensure_local_server(server_url: str) -> ServerReadyResult:
    """Make sure a local Dalston server answers at ``server_url``.

    Stable entry point for other programs (the MCP server uses it) that want
    the zero-config start `dalston transcribe` does: if the URL is local and
    nothing answers, start the background server and wait until it is healthy.

    A remote URL is left alone, and so is everything when ``DALSTON_BOOTSTRAP``
    is switched off. Blocking; call it from a thread in async code.

    Raises:
        LocalServerError: the server is not running and could not be started.
    """
    settings = load_bootstrap_settings(server_url)
    if not settings.enabled or not settings.target_is_local(server_url):
        return ServerReadyResult(started=False, skipped=True, managed=False)
    if _is_dalston_healthy(server_url):
        return ServerReadyResult(started=False, skipped=False, managed=False)

    try:
        from dalston_cli.bootstrap.preflight import _check_server_start_tool

        _check_server_start_tool(settings)
    except PreflightError as exc:
        raise LocalServerError(_with_hint(exc), missing_local_extra=True) from exc
    try:
        return ensure_local_server_ready(target_url=server_url, settings=settings)
    except ServerBootstrapError as exc:
        raise LocalServerError(_with_hint(exc)) from exc


def _with_hint(exc: PreflightError | ServerBootstrapError) -> str:
    return " ".join(part for part in (str(exc), exc.remediation) if part)


__all__ = [
    "BootstrapSettings",
    "LocalServerError",
    "ModelBootstrapError",
    "ModelEnsureResult",
    "ModelStatus",
    "PreflightError",
    "ensure_local_server",
    "ensure_model_ready",
    "load_bootstrap_settings",
    "read_model_status",
    "resolve_bootstrap_model",
    "run_preflight",
]
