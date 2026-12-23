"""`dalston bench`: measure accuracy and speed of models on a fixed dataset."""

from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from dalston_sdk.exceptions import DalstonError
from rich.markup import escape

from dalston_cli import __version__
from dalston_cli.bench import datasets, report
from dalston_cli.bench.runner import RESULT_SCHEMA, BenchmarkError, run_model
from dalston_cli.bootstrap import LocalServerError, ensure_local_server
from dalston_cli.main import state
from dalston_cli.output import console, error_console

app = typer.Typer(
    help="Measure word error rate and speed of models on a fixed dataset.",
    no_args_is_help=True,
)

DEFAULT_RESULTS = Path("docs/benchmarks/results")
DEFAULT_PAGE = Path("docs/benchmarks/README.md")


@app.command("run")
def run(
    models: Annotated[
        list[str],
        typer.Argument(help="Models to measure, by short name or id."),
    ],
    dataset: Annotated[
        str,
        typer.Option(
            "--dataset",
            "-d",
            help="Named dataset (librispeech-test-clean, librispeech-dummy) "
            "or the path of a JSON-lines manifest of your own audio.",
        ),
    ] = "librispeech-test-clean",
    limit: Annotated[
        int,
        typer.Option(
            "--limit", "-n", help="Use the first N utterances. 0 uses all of them."
        ),
    ] = 200,
    label: Annotated[
        str,
        typer.Option(
            "--label",
            help="Short name for where this ran, e.g. 'm2-macbook-air' or "
            "'g5-xlarge'. Results with the same label share a table.",
        ),
    ] = "",
    device: Annotated[
        str, typer.Option("--device", help="What the model ran on: cpu, cuda or mps.")
    ] = "cpu",
    hardware: Annotated[
        str | None,
        typer.Option(
            "--hardware",
            help="Describe the server's hardware when it is not this machine.",
        ),
    ] = None,
    language: Annotated[str, typer.Option("--language", "-l")] = "en",
    output: Annotated[
        Path, typer.Option("--output", "-o", help="Directory for result files.")
    ] = DEFAULT_RESULTS,
) -> None:
    """Transcribe a dataset with each model and record WER and RTF.

    WER is word error rate against the reference transcripts. RTF is
    processing time divided by audio time, measured around each API request;
    lower is faster. One utterance is transcribed at a time.

    Examples:

        dalston bench run whisper-tiny whisper-base

        dalston bench run whisper-turbo --limit 0 --label m2-macbook-air

        dalston bench run parakeet-v3 --device cuda --label g5-xlarge \\
            --hardware "AWS g5.xlarge, A10G 24 GB"
    """
    if not label:
        error_console.print(
            "[red]Error:[/red] --label is required: a short name for the machine "
            "the server runs on, e.g. --label m2-macbook-air."
        )
        raise typer.Exit(code=2)

    try:
        ensure_local_server(state.server)
        manifest = Path(dataset)
        if manifest.is_file():
            samples = datasets.load_manifest(manifest, limit)
            dataset_info = {"name": manifest.stem, "source": "manifest"}
        else:
            console.print(f"Preparing dataset [bold]{dataset}[/bold] ...")
            samples = datasets.prepare(dataset, limit)
            spec = datasets.DATASETS[dataset]
            dataset_info = {
                "name": spec.name,
                "source": spec.repo_id,
                "license": spec.license,
            }
    except (datasets.DatasetError, LocalServerError) as exc:
        # Escaped: Rich would read "[bench]" in the install hint as markup.
        error_console.print(f"[red]Error:[/red] {escape(str(exc))}")
        raise typer.Exit(code=1) from None
    dataset_info["subset"] = "all" if limit <= 0 else f"first {len(samples)} by id"

    machine = report.client_hardware()
    if hardware:
        machine = {"description": hardware}

    client = state.client
    failed = False
    for model in models:
        console.print(f"[bold]{model}[/bold]: {len(samples)} utterances")

        def progress(done: int, total: int) -> None:
            if done % 25 == 0 or done == total:
                console.print(f"  {done}/{total}")

        try:
            measured = run_model(
                client, model, samples, language=language, on_sample=progress
            )
            aliases: list[str] = []
            with contextlib.suppress(DalstonError):
                aliases = client.get_model(measured.model).aliases
        except (BenchmarkError, DalstonError) as exc:
            error_console.print(
                f"[red]Error:[/red] {escape(model)}: {escape(str(exc))}"
            )
            failed = True
            continue

        result = {
            "schema": RESULT_SCHEMA,
            **measured.as_dict(),
            "short_name": aliases[0] if aliases else None,
            "dataset": dataset_info,
            "label": label,
            "device": device,
            "hardware": machine,
            "language": language,
            "date": datetime.now(UTC).strftime("%Y-%m-%d"),
            "cli_version": __version__,
        }
        path = report.write_result(output, result)
        console.print(
            f"  WER {result['wer'] * 100:.2f}%  RTF {result['rtf']:.3f}  -> {path}"
        )
    if failed:
        raise typer.Exit(code=1)


@app.command("report")
def report_command(
    results: Annotated[
        Path, typer.Option("--results", help="Directory of result files.")
    ] = DEFAULT_RESULTS,
    page: Annotated[
        Path | None,
        typer.Option("--page", help="Markdown page whose generated block to update."),
    ] = None,
    check: Annotated[
        bool,
        typer.Option(
            "--check", help="Fail if the page is out of date; change nothing."
        ),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Print the results table, or write it into a Markdown page.

    Examples:

        dalston bench report

        dalston bench report --page docs/benchmarks/README.md
    """
    loaded = report.load_results(results)
    if as_json:
        typer.echo(json.dumps(loaded, indent=2))
        return
    table = report.render_table(loaded)
    if page is None:
        typer.echo(table)
        return
    if check:
        current = page.read_text(encoding="utf-8")
        if f"{report.TABLE_BEGIN}\n\n{table}\n\n{report.TABLE_END}" not in current:
            error_console.print(
                f"[red]{page} is out of date.[/red] Run: dalston bench report --page {page}"
            )
            raise typer.Exit(code=1)
        return
    changed = report.update_page(page, table)
    console.print(f"{page}: {'updated' if changed else 'already current'}")
