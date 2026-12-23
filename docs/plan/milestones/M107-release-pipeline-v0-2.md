# M107: Release Pipeline and v0.2

|                    |                                                              |
| ------------------ | ------------------------------------------------------------ |
| **Goal**           | Ship the first tagged release: packages on PyPI, one lite Docker image on GHCR, and a first-run command that works with no repository checkout |
| **Duration**       | 5–7 days                                                     |
| **Dependencies**   | M106 (Truthful First Run), M57 (Ghost Server + Zero-Config CLI Bootstrap), M59 (Runtime Isolation Profiles) |
| **Deliverable**    | Lite engine and model catalog packaged in the wheel, `local` install extra, tag-driven release workflow, `ghcr.io/.../dalston:lite` multi-arch image, release-gated smoke test, changelog, tag `v0.2.0` |
| **Status**         | In Progress                                                  |

**Status note:** Everything that can be done in the repository is done and gated in CI. The release itself is not: the PyPI names must be registered with trusted publishing and the `v0.2.0` tag pushed, both by the repository owner.

## Implementation notes

Differences from the plan below, and things found on the way:

- **Versions are static, not derived from the tag.** `hatch-vcs` needs git metadata, and the container builds copy only `pyproject.toml` and `dalston/` before installing. Each package reads its version from its own module; `scripts/check_versions.py` fails CI when they disagree and fails the release when the tag does not match.
- **The database migrations moved into the package** (`alembic/` → `dalston/db/migrations/`). Outside a checkout the server could not create its database, which broke every configuration that needs one, including API-key security and so the Docker image.
- **The local server can now run with API-key security.** Admin-key bootstrap was skipped in lite mode, and key expiry compared an aware timestamp with the naive one SQLite returns.
- **The `dalston` package has its own short readme** (`dalston/README.md`) for the same container-build reason.
- **The image is built from source in a build stage**, not from wheels passed in, so `docker build` works on its own. The release workflow builds it once for the smoke test (amd64) and again for both platforms when publishing.
- **`dalston[lite]` installs without PyTorch.** Measured in M106: about 510 MB in a clean virtualenv.
- `dalston serve` was not added; the image runs `python -m uvicorn` directly.

## User Story

> *"As a developer, I want to install Dalston with one command and transcribe a file without cloning anything, so that trying it costs me a minute, not an afternoon."*

---

## Outcomes

| Scenario | Current | After M107 |
| -------- | ------- | ---------- |
| Install | `git clone`, then `pip install -e` for the server extras and the CLI | `uv tool install "dalston-cli[local]"` (or `pip install`) |
| Zero-install try-out | Not possible | `uvx --from "dalston-cli[local]" dalston transcribe file.wav` |
| Run lite server outside the repo | Fails: the transcribe engine is loaded from the repo-relative path in `lite_transcribe_engine_ref`, and model YAMLs are read from `repo/models/` | Engine and catalog are package data; the working directory does not matter |
| Docker without compose | Not documented; `make dev` builds about 13 images locally | `docker run -p 8000:8000 -v dalston:/data ghcr.io/<owner>/dalston:lite` |
| Versions | `0.1.0` in three `pyproject.toml` files, no tags, no changelog | One version source, `v0.2.0` tag, `CHANGELOG.md`, GitHub release |
| Licence metadata | Root is Apache-2.0, `cli/pyproject.toml` says MIT | One licence across all published packages |

---

## Motivation

M60 has been "Planned" since March and bundles five channels, signing, SBOMs
and upgrade/rollback contracts into one milestone. That scope is why it has not
started. M107 is the smallest slice of M60 that lets a stranger install the
product: the pip channel and one Docker image, released from a tag.

Everything else in M60 (installer script, binaries, provenance attestations,
the GPU lite image, `dalston-aws setup --lite`) stays in M60, which should be
re-scoped to "what M107 did not do" when this lands.

Releasing first, before further product work, also changes the working rhythm:
once the pipeline exists, each later milestone ends in a release someone can
install.

---

## Architecture

```
git tag v0.2.0
      │
      ▼
┌───────────────────────── release.yml ─────────────────────────┐
│                                                                │
│  build wheels + sdists ──▶ install into clean venv ──▶ smoke  │
│  (dalston-sdk, dalston,     (from built files,        (M106    │
│   dalston-cli)               not from the repo)        script) │
│                                                          │     │
│                              ┌───────────────────────────┤     │
│                              ▼                           ▼     │
│                    PyPI trusted publishing      build + push   │
│                    sdk ▶ dalston ▶ cli          dalston:lite   │
│                                                 amd64 + arm64  │
│                              │                           │     │
│                              └────────────┬──────────────┘     │
│                                           ▼                    │
│                                   GitHub release notes         │
└────────────────────────────────────────────────────────────────┘
```

---

## Steps

### 107.0: Names and ownership

**Deliverables:**

As of 2026-12-23 the names `dalston`, `dalston-sdk`, `dalston-cli` and
`dalston-mcp` are all unclaimed on PyPI (the JSON API returns 404 for each).
Register them first, before any other work, with trusted publishing bound to
this repository; an unclaimed name can be taken by anyone in the meantime.

---

### 107.1: Make lite mode independent of the repository

**Files modified:**

- `dalston/engines/faster_whisper/` *(new package)* — the batch engine currently at `engines/stt-transcribe/faster-whisper/batch_engine.py`, importable as a module
- `engines/stt-transcribe/faster-whisper/batch_engine.py` — becomes a thin re-export so the container build is unchanged
- `dalston/config.py` — `lite_transcribe_engine_ref` default becomes a module reference (`dalston.engines.faster_whisper:FasterWhisperBatchEngine`)
- `dalston/engine_sdk/engine_loader.py` — it already accepts dotted `module:Class` references, but resolves `engines.*` names to paths relative to the working directory; confirm an installed package module resolves with no repo present and add a test
- `dalston/catalog/models/*.yaml` *(moved from `models/`)* — shipped as package data; `models/` stays as a symlink or is updated in the Docker and CI paths that reference it
- `dalston/gateway/services/model_yaml_loader.py` — `DEFAULT_MODELS_DIR` resolved with `importlib.resources`
- `pyproject.toml` — hatch wheel config to include the catalog; new `lite` extra

**Deliverables:**

```toml
[project.optional-dependencies]
lite = [
    "dalston[gateway,orchestrator,engine-sdk]",
    "faster-whisper>=1.2.1",
    "numpy>=2.4.6",
]
```

Diarization is **not** in `lite`: the current lite diarize default is
`nemo-msdd`, which pulls the NeMo stack. Diarization in lite stays opt-in and
out of the first-run path until a lighter default exists.

Record the installed size of `dalston[lite]` in a clean venv. Target: no
PyTorch. Today the engine's `requirements.txt` lists `torch` and `torchaudio`
"for GPU support, model handling, and Silero VAD"; faster-whisper itself runs
on CTranslate2, so the work is to find what in the batch path truly needs them. If an import chain in `dalston/engine_sdk` pulls torch at module
import time, make that import lazy.

---

### 107.2: CLI owns the one-line install

**Files modified:**

- `cli/pyproject.toml` — `local` extra, licence, Python floor
- `cli/dalston_cli/bootstrap/preflight.py` — remediation text and check
- `cli/dalston_cli/bootstrap/server_manager.py` — no dependency on a `uvicorn` executable on `PATH`

**Deliverables:**

```toml
[project.optional-dependencies]
local = ["dalston[lite]"]
```

The `dalston` command is declared by `dalston-cli`, so installing
`dalston-cli[local]` as a tool exposes it and brings the server with it.
Installing plain `dalston-cli` stays a thin remote client.

The server manager already launches `sys.executable -m uvicorn`; the preflight
check should test `importlib.util.find_spec("uvicorn")`, and its remediation
becomes `pip install "dalston-cli[local]"`.

Align `requires-python` (`>=3.11` everywhere; the CLI currently says `>=3.10`)
and set the CLI licence to Apache-2.0 to match the root and `LICENSE`.

---

### 107.3: Single version source and changelog

**Files modified:**

- `pyproject.toml`, `cli/pyproject.toml`, `sdk/pyproject.toml` — dynamic version from the git tag (`hatch-vcs`)
- `CHANGELOG.md` *(new)*
- `CONTRIBUTING.md` — release procedure

**Deliverables:**

All three packages release together with the same version. `dalston-cli`
pins `dalston-sdk` and `dalston[lite]` to the same minor (`~=0.2.0`).
The changelog has one section per release, written for users, not a commit dump.

---

### 107.4: Lite Docker image

**Files modified:**

- `docker/Dockerfile.lite` *(new)*
- `.github/workflows/build-lite.yml` *(new)* — builds on `main` and `v*` tags, `linux/amd64` and `linux/arm64`
- `Makefile` — `make build-lite`, `make run-lite`

**Deliverables:**

One CPU image: `python:3.13-slim`, installs the built wheels with the `lite`
extra, `DALSTON_MODE=lite`, data in `/data` (SQLite, artifacts, model cache),
`HEALTHCHECK` on `/health`. The entrypoint is the same `python -m uvicorn
dalston.gateway.main:app` invocation the CLI's ghost-server manager launches,
bound to `0.0.0.0`; the CLI has no foreground `serve` command today (only
`dalston server status` and `stop`), and adding one is optional here.

Security posture must be explicit: the image listens on all interfaces, so it
does **not** default to `DALSTON_SECURITY_MODE=none`. On first start it prints
a generated API key, or the user passes one.

---

### 107.5: Release workflow with a smoke gate

**Files modified:**

- `.github/workflows/release.yml` *(new)*
- `scripts/first_run_smoke.sh` — accept a wheel directory so it can test built artifacts

**Deliverables:**

On a `v*` tag:

1. build sdist and wheel for the three packages;
2. on Linux and macOS, install **from the built files** into a clean venv outside the checkout and run the M106 smoke script;
3. run the lite image and transcribe one file through its HTTP API;
4. only then publish to PyPI (order: `dalston-sdk`, `dalston`, `dalston-cli`) using trusted publishing, push the image tags `:0.2.0`, `:0.2` and `:lite`, and create the GitHub release from the changelog section.

No long-lived PyPI token is stored in the repository.

---

### 107.6: Docs and the first release

**Files modified:**

- `README.md` — quickstart becomes the one-line install
- `docs/guides/01-quickstart.md`, `docs/guides/23-using-the-cli.md`, `cli/README.md`
- `docs/guides/installation.md` *(new)* — pip and Docker channels only
- `docs/plan/milestones/M60-one-line-distribution-packaging-clean-cut.md` — re-scope to the remaining channels

**Deliverables:**

Tag `v0.2.0`. Adopt a two-week release cadence from here: a release goes out
if `main` is green, whether or not a milestone finished.

---

## Non-Goals

- **Installer script, Homebrew formula, standalone binaries** — remain in M60.
- **Signing, SBOM, provenance attestations** — remain in M60; trusted publishing is the baseline here.
- **GPU lite image** — remains in M60; the existing per-engine GPU images are unchanged.
- **Publishing the per-engine images for end users** — they stay deployment plumbing.
- **Windows** — not claimed until a smoke job covers it.
- **Short model names** — M108.

---

## Deployment

The move of `models/` into the package changes paths referenced by Dockerfiles,
compose volume mounts and CI scripts. Land 107.1 on its own, run `make validate`
and a full `make dev` once, and only then continue. The existing engine image
workflows must stay green on that commit.

---

## Verification

```bash
# Outside any checkout, clean environment
cd "$(mktemp -d)"
uvx --from "dalston-cli[local]" dalston transcribe /path/to/audio.wav --format json | jq -e '.text | length > 0'

# Docker channel
docker run -d --name dalston-lite -p 8000:8000 -v dalston-data:/data ghcr.io/<owner>/dalston:lite
curl -sf http://localhost:8000/health

# Versions agree
pip index versions dalston dalston-sdk dalston-cli
```

---

## Checkpoint

- [ ] PyPI names secured; trusted publishing configured
- [x] Lite server starts and transcribes from a directory that is not the repo (CI: `first-run`, built wheels)
- [x] `dalston[lite]` installs without PyTorch (or the reason it cannot is documented)
- [ ] `dalston-cli[local]` one-line install works on Linux and macOS (works from built wheels in CI; from PyPI once published)
- [x] One licence and one Python floor across the three packages
- [ ] `dalston:lite` image published for amd64 and arm64, not open by default (image builds and is smoke-tested in CI with API-key security on; published by the first tag)
- [x] Release workflow refuses to publish when the smoke gate fails (publish jobs `need` both smoke jobs; not yet exercised by a real tag)
- [ ] `CHANGELOG.md` and GitHub release for `v0.2.0` (changelog written; release created by the tag)
- [ ] README quickstart is the published install command (README documents it as available from v0.2.0; switch the primary command once published)
- [x] M60 re-scoped to the remaining channels
