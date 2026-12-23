# M106: Truthful First Run

|                    |                                                              |
| ------------------ | ------------------------------------------------------------ |
| **Goal**           | Make the README's first command work on a clean machine, keep it working with a CI gate, and remove the dead code and stale claims a newcomer trips over |
| **Duration**       | 3–4 days                                                     |
| **Dependencies**   | M57 (Ghost Server + Zero-Config CLI Bootstrap), M56 (Lite Mode Infra Backends) |
| **Deliverable**    | Fixed default model, first-run smoke job in CI on Linux and macOS, time-to-first-transcript number published per run, dead-code removal, README rewritten around the local-server use case |
| **Status**         | Completed                                                    |

**Status note:** The `first-run` CI job exists but is not yet a required check; that is a branch-protection setting. macOS is exercised by CI only.

## User Story

> *"As a developer who has just found Dalston, I want the first command in the README to produce a transcript, so that I keep reading instead of closing the tab."*

---

## Outcomes

| Scenario | Current | After M106 |
| -------- | ------- | ---------- |
| `dalston transcribe file.wav` with no `--model` on a fresh checkout | Fails with HTTP 500 (reproduced 2026-12-23, see 106.1). The default name `distil-small` is never used: the CLI skips model ensure, lite mode drops the requested model, and the engine falls back to its own default, `large-v3-turbo` | Succeeds; the default model is a real catalog entry, the requested model is honoured, and a test fails if either stops being true |
| A change breaks the lite first-run path | Nothing notices. CI runs `pytest -m 'not e2e and not benchmark'` with fakes; no workflow starts a server | A CI job installs the packages, runs the README command against a real audio file, and fails the build if no transcript comes back |
| "How long does first run take?" | Unknown. The quickstart says 2–3 minutes for the Docker path, unmeasured | Each CI run prints seconds from install start to transcript, cold and warm |
| Newcomer reads `CLAUDE.md`, `Makefile`, `pyproject.toml` | References to a `session_router` package that no longer exists, an `llm-cleanup` engine that was never built, a `dalston/schemas/` described as Pydantic schemas | Stale references removed |
| README pitch | Leads with pluggable pipelines and cloud cost | Leads with "local speech-to-text server you can point your code or your agent at"; distributed deployment is the scale-out section |

---

## Motivation

The project's stated ambition is to be the Ollama of speech recognition. That
promise is made or broken in the first five minutes, and today nothing in the
repository exercises those five minutes end to end. Every later milestone in
this sequence (M107 publishing, M108 short model names, M109 MCP server) builds
on the lite first-run path, so it needs a gate before it gets a release.

The clean-up is in the same milestone on purpose: it is cheap, and each piece
of dead code is something a new contributor has to work out is dead.

---

## Steps

### 106.1: Reproduce on a clean machine and record what breaks

**Files modified:**

- `docs/reports/M106-first-run-audit.md` *(new)*

**Deliverables:**

A first pass was run on 2026-12-23 in a Linux container (Python 3.12 venv,
`pip install -e ".[gateway,orchestrator]" -e ./sdk -e ./cli`, then the README
command with `DALSTON_SECURITY_MODE=none`). The server started and the job
failed with HTTP 500. Peeling the failures one at a time:

1. **Engine dependencies are not installed by any extra.** First error:
   `No module named 'numpy'` from the venv executor. The engine needs
   `engines/stt-transcribe/faster-whisper/requirements.txt`, which includes
   `torch` and `torchaudio`.
2. **Model source defaults to S3 in lite mode.** Next error:
   `DALSTON_MODEL_SOURCE=s3 but DALSTON_S3_BUCKET is not set`
   (`dalston/engine_sdk/model_storage.py` defaults to `s3`). Lite must default
   to `hf` or `auto`.
3. **The requested model is dropped.** The engine logs
   `Unknown fields in TranscriptionRequest config (ignored): [... 'model_transcribe' ...]`
   and uses `FasterWhisperBatchEngine.DEFAULT_MODEL = "large-v3-turbo"`. So
   `--model` has no effect in lite mode, and first run downloads a large model.
4. **Model ensure is skipped.** The CLI prints
   `Bootstrap: distributed mode, skipping model auto-ensure for 'distil-small'`
   although the server it just started is in lite mode. That is why the
   non-existent `distil-small` id never produces a "not registered" error.
5. With `DALSTON_MODEL_SOURCE=hf` the run reached the model download; the test
   environment blocks huggingface.co, so nothing past that point is verified.

Also seen: a `runpy` RuntimeWarning from `venv_executor` on every run, and the
whole engine stderr is returned to the client inside the 500 body.

Still to do in this step: repeat on a clean macOS machine and on Linux with
network access to the model host, and confirm these further suspects:

1. `preflight.py` tells the user to run `pip install -e ".[gateway]"`, which
   presumes a repo checkout.
2. `lite_transcribe_engine_ref` in `dalston/config.py` is a repo-relative path,
   so the server must be started from the repo root. (Fixed properly in M107;
   here only documented.)
3. The lite diarize default points at `nemo-msdd`, which the compose file calls
   legacy.

The report is the input for 106.2 and for M107.

---

### 106.2: Fix the default model and honour `--model` in lite

**Files modified:**

- `cli/dalston_cli/bootstrap/settings.py` — `DEFAULT_MODEL` becomes the id of an existing `models/*.yaml` entry
- `cli/dalston_cli/commands/transcribe.py` — detect a lite local server correctly so model ensure runs; remove the `-m fast` example unless the alias exists (M108 adds it)
- `dalston/orchestrator/lite_main.py` — pass the resolved model to the engine as `loaded_model_id` instead of an ignored `model_transcribe` field
- `dalston/engine_sdk/model_storage.py` (or lite settings) — model source defaults to Hugging Face when `DALSTON_MODE=lite`
- `dalston/gateway/api/v1/transcription.py` — lite failures return a short message; engine stderr goes to the log, not the response body
- `tests/unit/test_cli_model_bootstrap.py` — replace the hard-coded `distil-small` strings
- `tests/unit/test_default_model_in_catalog.py` *(new)*
- `tests/integration/test_lite_model_selection.py` *(new)* — the model the engine loads is the model that was requested

**Deliverables:**

Pick the default by measurement, not taste: the smallest catalog model that
gives a usable English transcript on CPU for the bundled `tests/audio` files.
`Systran/faster-whisper-base` is the likely answer. The engine's own
`large-v3-turbo` fallback stays for the container path but must not be what a
first-time laptop user downloads.

```python
def test_cli_default_model_is_in_catalog() -> None:
    ids = {entry.id for entry in load_model_yamls()}
    assert DEFAULT_MODEL in ids
```

Until M107 adds a `lite` extra, the README must list the engine requirements
install step explicitly, because no extra installs them.

M108 later replaces the full id with a short name; the tests stay.

---

### 106.3: First-run smoke job in CI

**Files modified:**

- `.github/workflows/ci.yml` — new `first-run` job
- `scripts/first_run_smoke.sh` *(new)*
- `Makefile` — `make first-run-smoke` target that runs the same script locally

**Deliverables:**

A job on `ubuntu-latest` and `macos-latest` that:

1. creates a fresh virtualenv and installs exactly what the README tells a user to install;
2. runs the README command on `tests/audio/test_merged.wav` with the smallest
   model (`Systran/faster-whisper-tiny`, to keep the job short);
3. asserts the output is JSON with non-empty `text`;
4. runs it a second time against the already-running ghost server;
5. writes cold and warm wall-clock seconds to the job summary.

The model download is cached with `actions/cache` keyed on the model id.
The job is required for merge. It deliberately uses no fakes.

Per the repository rule on environment variables, the script uses standalone
`export` lines, not inline prefixes.

---

### 106.4: Remove dead code and stale references

**Files modified:**

- `pyproject.toml` — drop the `session-router` extra and the `dalston.session_router.*` mypy override
- `.github/workflows/ci.yml`, `Makefile` — stop installing/mentioning that extra
- `CLAUDE.md`, `AGENTS.md`, `GEMINI.md` — remove `session_router`, `llm-cleanup`, and the Pydantic description of `dalston/schemas/`
- `tmp/`, `debug/`, root `PLAN.md` — delete from git (move `PLAN.md` content to an issue if still wanted)
- `dalston/orchestrator/registry.py`, `dalston/orchestrator/realtime_registry.py` — delete the re-export shims after updating importers
- `scripts/generate_catalog.py` — fix the generator bug that emits the image name `dalston/stt-None-whisper-align-pyannote`
- `engines/stt-merge/final-merger/` — delete **only if** the grep gate below is clean

**Deliverables:**

Each deletion is its own commit so it can be reverted alone. Gate for the
merger removal:

```bash
grep -rn "final-merger\|final_merger\|stt-merge" dalston/ cli/ sdk/ docker-compose*.yml \
  | grep -v "^dalston/orchestrator/generated_catalog.json"
```

If lite mode still imports it, leave it and record that in the M106 report;
it goes away when lite and distributed orchestration converge.

Renaming the `dalston_session_router_*` Prometheus metrics is **not** in scope:
it would break existing dashboards.

---

### 106.5: README and plan hygiene

**Files modified:**

- `README.md` — new opening section; quickstart shows only commands the smoke job runs
- `cli/README.md`, `docs/guides/23-using-the-cli.md` — stop saying `pip install dalston-cli` until M107 publishes it
- `docs/guides/01-quickstart.md` — replace the unmeasured "2–3 minutes" with the measured numbers
- `docs/plan/README.md` — reconcile the index with the status line in each milestone file
- `docs/plan/milestones/M*.md` — normalise every Status value to one of `Not Started`, `In Progress`, `Completed`, `Rolled Back` (detail goes in a note below the table)
- `scripts/check_docs.py` — fail when a milestone Status is outside that set or disagrees with the index

**Deliverables:**

The README states the position in two sentences: Dalston is a local
speech-to-text server with OpenAI- and ElevenLabs-compatible APIs; the same
server scales out to a GPU fleet when you need it.

---

## Non-Goals

- **Publishing packages** — M107.
- **Short model names** — M108. This milestone only makes the existing default real.
- **Making lite mode run from outside the repo** — needs the engine packaged into the wheel; M107.
- **Merging the lite and distributed pipelines** — separate, larger milestone.
- **Docker-path first-run test** — the Docker path builds about 13 images; a CI gate for it belongs with a prebuilt-image story.

---

## Verification

```bash
# Same script CI runs
make first-run-smoke

# Default model exists in the catalog
pytest tests/unit/test_default_model_in_catalog.py -q

# No stale references left
grep -rn "session_router\|session-router\|llm-cleanup" \
  CLAUDE.md AGENTS.md GEMINI.md Makefile pyproject.toml .github/ && echo FAIL || echo PASS

# Plan index and milestone files agree
make docs-check
```

---

## Checkpoint

- [x] First-run audit report written from a clean Linux run ([report](../../reports/M106-first-run-audit.md)); macOS is covered by CI, not yet by hand
- [x] CLI default model resolves on a fresh lite server; catalog test in place
- [x] `--model` is honoured in lite mode; lite model source defaults to Hugging Face
- [ ] `first-run` CI job green on Linux and macOS and required for merge (job added; marking it required is a branch-protection setting)
- [x] Cold and warm time-to-first-transcript visible in the job summary
- [x] `session-router` extra, `orchestrator/registry.py` shim, `final-merger`, `tmp/`, `debug/`, root `PLAN.md` removed (`realtime_registry.py` kept: it holds Redis key constants in active use)
- [x] Catalog generator no longer emits `stt-None-...`
- [x] README rewritten; no doc tells users to install an unpublished package
- [x] Milestone statuses normalised and checked by `make docs-check`
