# M106 first-run audit

**Date:** 2026-12-23
**Scope:** What happens when a new user follows the README on a clean machine, with no Docker.
**Environment:** Linux x86-64 container, Python 3.12 virtualenv, CPU only. macOS has not been run by hand; the `first-run` CI job covers it from now on.

## Result before M106

The README's first command failed with HTTP 500. Fixing each failure exposed the next one. Eight separate defects stood between a clean machine and a transcript.

| # | Symptom | Cause | Fix |
| --- | --- | --- | --- |
| 1 | `No module named 'numpy'` from the engine subprocess | No install extra pulled in the faster-whisper engine's dependencies | New `lite` extra in `pyproject.toml`; the request now fails early with 422 and an install hint if they are missing |
| 2 | `DALSTON_MODEL_SOURCE=s3 but DALSTON_S3_BUCKET is not set` | Model source defaulted to S3 in every mode | Defaults to Hugging Face when `DALSTON_MODE=lite` |
| 3 | `--model` had no effect | Lite mode passed the request's `model_transcribe` to the engine, which ignores that field and fell back to its own default, `large-v3-turbo` | `dalston/orchestrator/lite_models.py` resolves the model and passes it as `loaded_model_id` |
| 4 | `Bootstrap: distributed mode, skipping model auto-ensure for 'distil-small'` | The CLI read `DALSTON_MODE` from its own environment, not from the server it had just started in lite mode | A CLI-managed server is always treated as lite |
| 5 | Default model `distil-small` does not exist | Only ever referenced by the CLI and by tests using fakes | Default is `Systran/faster-whisper-base`; a test checks it against the catalog |
| 6 | `open() got an unexpected keyword argument 'metadata_errors'` | faster-whisper 1.2.1 calls `av.open(..., metadata_errors=...)`; PyAV 19 removed it; faster-whisper only requires `av>=11` | `av>=11,<19` in the `lite` extra and in the engine's `requirements.txt` |
| 7 | `--format json` output was not valid JSON when piped | Rich hard-wrapped the output at 80 columns, inserting raw newlines inside strings | Transcripts are written with plain `typer.echo` |
| 8 | An explicit `--model` failed with "not registered on this server" | The CLI checked the model registry, which is empty in lite mode | In lite mode the server validates the model against the catalog and the engine fetches it on first use |

Found along the way:

- **The CLI refused to start the server unless a `uvicorn` executable was on `PATH`**, which it is not when the CLI runs from an unactivated virtualenv or a tool install. The first CI run of the smoke job caught this. The check now tests that the package is importable.
- **A `runpy` RuntimeWarning** was printed by the engine subprocess on every run. The child now starts through `python -m dalston.engine_sdk.executors`.
- **The model catalog path was wrong outside Docker.** `model_yaml_loader.py` resolved `models/` one directory above the repository root, so the catalog silently loaded empty in local development. Fixed.
- **Engine stderr was returned to API clients** inside the 500 body, including file paths and warnings. The response now carries a one-line summary; the full output goes to the server log.
- **Defect 6 very likely affects a freshly built faster-whisper Docker image too**, because `engines/stt-transcribe/faster-whisper/requirements.txt` did not cap PyAV either. This was not verified by building the image.

## Result after M106

Measured with `scripts/first_run_smoke.sh` in the same container, `Systran/faster-whisper-tiny`, warm package cache:

| Step | Seconds |
| --- | --- |
| Install | 4.4 |
| Cold first transcript (server start + model download) | 11.1 |
| Warm transcript | 3.2 |
| Clean machine to first transcript | 15.5 |

The lite install has no PyTorch and is about 510 MB on disk.

## Also removed

- `engines/stt-merge/final-merger/` and its four tests. Distributed mode stopped using it in M68, and nothing under `dalston/`, `cli/`, `sdk/` or the compose files referenced it.
- The `session-router` install extra, `dalston/orchestrator/registry.py`, `tmp/`, `debug/` and the root `PLAN.md`.

## Known gaps, not fixed here

- **The server must be started from the repository root.** `lite_transcribe_engine_ref` is a repo-relative path. M107 packages the engine.
- **The model registry is empty in lite mode**, so `GET /v1/models` and `dalston models list` return nothing there.
- **Every lite job spawns a new engine subprocess and reloads the model.** The warm run above is 3.2 s for 5.6 s of audio, most of it process start and model load.
- **The engine logs "Unknown fields in TranscriptionRequest config (ignored)"** on every lite job, because the whole request parameter dict is passed as stage config.
- **`tests/integration/test_runtime_profile_venv.py::test_lite_pipeline_routes_venv_stage_execution` fails locally** when the repository has no `.venv/` directory. It was failing before this work.
- **Four engine test files fail when PyTorch is installed but `transformers` is not** (`test_phoneme_align_engine`, `test_combo_engine`, `test_parakeet_batch_contract`, `test_vocabulary`). Their skip guards check for `torch` only. They fail the same way on `main` and are skipped in CI.
- **`dalston/orchestrator/realtime_registry.py` was kept.** It is not only a re-export: it holds Redis key constants in active use.
