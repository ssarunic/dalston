# M108: Short Model Names

|                    |                                                              |
| ------------------ | ------------------------------------------------------------ |
| **Goal**           | Let users refer to any catalog model by a short, memorable name everywhere a model id is accepted, and add Whisper large-v3-turbo as the first model shipped under the new scheme |
| **Duration**       | 4–5 days                                                     |
| **Dependencies**   | M46 (Model Registry as Source of Truth), M106 (Truthful First Run) |
| **Deliverable**    | `aliases` field in model YAML, `model_aliases` table, one resolver used by REST, WebSocket and CLI, `dalston pull` / `dalston models list` showing short names, turbo catalog entry, uniqueness check in CI |
| **Status**         | Completed                                                    |

## Implementation notes

Differences from the plan below:

- **No `model_aliases` table.** Aliases are defined only in the model YAML and never change at runtime, so `dalston/catalog/aliases.py` builds an in-memory index from the packaged catalog. That avoids a migration, seeding and stale-row clean-up, a per-request query, and one more copy of data the YAML already holds. It also works in lite mode, where the registry database is created lazily.
- **Resolution has one entry point for lookups, `ModelRegistryService.get_model`**, which every model route, pull, delete and the real-time path already call. Batch submission and the lite pipeline call `resolve_alias` directly because they do not look the model up in the registry.
- **Tiers:** `fast` is `whisper-base`, `balanced` is `whisper-turbo`, `accurate` is `whisper-large-v3`. All three run on the CPU-only local server, which a test enforces. The CLI default is `fast`.
- **`whisper-turbo` needed no code change**, only the YAML file. Its RTF fields are empty: the only audio available where this was built was a six-second clip, which does not give a meaningful figure. Load and transcription on CPU were verified.
- **The lite registry is now seeded from the catalog** on first database use, so `dalston models list` and `GET /v1/models` are no longer empty on the local server.
- `speech_to_text.py` (ElevenLabs route) is unchanged: it does not honour a model choice.

## User Story

> *"As a user, I want to type `dalston pull whisper-turbo` instead of looking up a Hugging Face repository path, so that choosing a model is as easy as it is with Ollama."*

---

## Outcomes

| Scenario | Current | After M108 |
| -------- | ------- | ---------- |
| Pull a model | `dalston models pull Systran/faster-whisper-large-v3` | `dalston pull whisper-large-v3` (full id still works) |
| Transcribe with a named model | `--model Systran/faster-whisper-base`; the help text advertises `-m fast`, which is not implemented | `--model whisper-base`; `fast`, `balanced` and `accurate` resolve to real models |
| Native API `model` field | Exact registry id only (`ModelRegistryService.get_model` is an equality lookup) | Id or alias; the response reports the canonical id |
| List models | Ids are a mix of HF paths and internal names | A `name` column with the short name first, id second |
| Latest Whisper | Turbo is the faster-whisper engine's hidden fallback but has no entry in `models/`, so it cannot be listed, pulled or chosen | `whisper-turbo` available, CPU-capable |
| Adding a model to an existing engine | YAML file with a full id | Same YAML, plus one `aliases:` line |

---

## Motivation

Model ids today are whatever the upstream publisher chose:
`Systran/faster-whisper-large-v3`, `parakeet-tdt-0.6b-v3`,
`pyannote-speaker-diarization-community-1`. They are correct and unmemorable.
The only friendly names in the system are the OpenAI compatibility names
(`whisper-1`, `gpt-4o-transcribe`), which are a separate hard-coded map in
`dalston/gateway/api/v1/openai_audio.py`.

Short names are also the cheapest piece of the wider "one manifest" clean-up:
they establish the model YAML as the place where naming lives, without touching
the engine catalog or the routing code.

---

## Architecture

```
  "whisper-turbo"        "Systran/faster-whisper-base"       "whisper-1"
        │                            │                           │
        ▼                            ▼                           ▼
┌────────────────────────────────────────────────┐    ┌────────────────────┐
│ ModelRegistryService.resolve_model_id(name)    │    │ OpenAI compat map  │
│                                                │    │ (unchanged, runs   │
│  1. exact registry id        → id              │◀───│  first on OpenAI   │
│  2. alias (case-insensitive) → id              │    │  routes only)      │
│  3. not found                → ModelNotFound   │    └────────────────────┘
│     with "did you mean" suggestions            │
└───────────────────────┬────────────────────────┘
                        ▼
              canonical registry id
     (the only form stored on jobs, sessions and tasks)
```

---

## Steps

### 108.1: Naming rules and the alias field

**Files modified:**

- `models/*.yaml` — add `aliases:` to every entry (path may be `dalston/catalog/models/` after M107)
- `dalston/gateway/services/model_yaml_loader.py` — parse and validate `aliases`
- `docs/specs/MODELS.md` — naming rules

**Deliverables:**

```yaml
id: Systran/faster-whisper-large-v3
aliases:
  - whisper-large-v3
```

Rules, enforced by the loader:

- lowercase `[a-z0-9.-]`, no slashes, 3–40 characters;
- shape is `family[-size][-version]`: `whisper-base`, `whisper-large-v3`, `whisper-turbo`, `distil-whisper-large-v3`, `parakeet-v3`, `parakeet-ctc-1.1b`, `voxtral-mini`, `pyannote-community-1`, `sortformer-4spk`;
- the short name names the **model**, not the runtime. Where the same weights exist for several runtimes (Parakeet in NeMo, ONNX and Core ML), the alias goes to one default build and the others get a suffix: `parakeet-v3`, `parakeet-v3-onnx`, `parakeet-v3-coreml`;
- an alias may not equal any model id, any other alias, or a reserved OpenAI/ElevenLabs compatibility name.

Three tier names are reserved aliases that move over time: `fast`, `balanced`,
`accurate`. Each is listed on exactly one transcribe model.

---

### 108.2: Storage and seeding

**Files modified:**

- `dalston/db/models.py` — `ModelAliasModel`
- `alembic/versions/<new>.py` *(new)* — `model_aliases` table; must also apply on the lite SQLite track
- `dalston/gateway/services/model_registry.py` — `seed_from_yamls` upserts aliases

**Deliverables:**

```python
class ModelAliasModel(Base):
    __tablename__ = "model_aliases"

    alias: Mapped[str] = mapped_column(String(64), primary_key=True)
    model_id: Mapped[str] = mapped_column(ForeignKey("models.id"), index=True)
```

No cascade: deleting a model deletes its aliases explicitly in the service.
Seeding removes aliases that are no longer in any YAML so a renamed alias does
not linger. Models registered at runtime through the Hugging Face resolver have
no aliases; that is acceptable.

---

### 108.3: One resolver, used everywhere

**Files modified:**

- `dalston/gateway/services/model_registry.py` — `resolve_model_id()`; eager-load aliases in list queries
- `dalston/gateway/api/v1/models.py` — get, pull, delete and list routes resolve first; responses gain `aliases: list[str]`
- `dalston/gateway/api/v1/transcription.py` — native `model` parameter resolves through the service
- `dalston/gateway/api/v1/realtime.py` — native realtime `model` parameter
- `dalston/gateway/api/v1/speech_to_text.py` — only if `model_id` is honoured there; today the parity notes say it is ignored
- `web/src/api/types.ts`, `web/src/pages/Models.tsx` — show the short name

**Deliverables:**

```python
async def resolve_model_id(self, db: AsyncSession, name: str) -> str:
    """Return the canonical registry id for an id or alias.

    Raises ModelNotFoundError carrying up to three close matches.
    """
```

Handlers call the service and nothing else; no alias logic in `api/`.
The list endpoint fetches aliases in one query, not one per model.
Jobs, sessions and task payloads continue to store the canonical id, so
engines, routing and stored data are unaffected.

---

### 108.4: CLI

**Files modified:**

- `cli/dalston_cli/commands/models.py` — short name column; `--json` includes `aliases`
- `cli/dalston_cli/main.py` — top-level `dalston pull <name>` as a shortcut for `dalston models pull`
- `cli/dalston_cli/bootstrap/settings.py` — `DEFAULT_MODEL` becomes a tier alias
- `cli/dalston_cli/bootstrap/model_manager.py` — "not registered" error prints the server's suggestions
- `sdk/dalston_sdk/` — model types gain `aliases`

**Deliverables:**

The CLI does not resolve names itself; it sends what the user typed and the
server resolves. That keeps one implementation and lets a newer server teach an
older CLI new names.

---

### 108.5: Whisper large-v3-turbo

**Files modified:**

- `models/faster-whisper-large-v3-turbo.yaml` *(new)*
- `docs/guides/12-engine-presets-catalog.md`

**Deliverables:**

A config-only addition for the existing `faster-whisper` engine, aliased
`whisper-turbo`. The engine already uses `large-v3-turbo` as its built-in
fallback (`FasterWhisperBatchEngine.DEFAULT_MODEL`), so the weights load today;
what is missing is the catalog entry that makes the model listable, pullable
and selectable by name. Confirm the CTranslate2 source repository against
faster-whisper's own model map at implementation time rather than copying one
from memory. `rtf_gpu` and `rtf_cpu` are filled from a measured run, with the
hardware noted in a comment, not estimated.

This step is the test of the claim that a new model for an existing engine is a
single YAML pull request. If it needs a code change, record why in the PR.

---

### 108.6: CI guard

**Files modified:**

- `scripts/validate_model_aliases.py` *(new)*
- `.github/workflows/ci.yml`
- `tests/unit/test_model_aliases.py` *(new)*

**Deliverables:**

Fails when an alias breaks the naming rules, collides with an id, another alias
or a compatibility name, or when `fast`, `balanced` or `accurate` is not
assigned to exactly one transcribe model.

---

## Non-Goals

- **Ollama-style `name:tag` syntax** — tags imply quantisation variants, which the catalog does not model yet. Flat names now; tags can be added later without breaking them.
- **Changing OpenAI or ElevenLabs model-name handling** — those maps describe someone else's product names and stay separate.
- **Merging the engine catalog, model YAML and compose definitions into one manifest** — later milestone; this one only adds a field.
- **User-defined aliases through the API** — not needed for the catalog; adds an auth and audit surface.
- **Renaming canonical ids** — stored on existing jobs; aliases make it unnecessary.

---

## Deployment

The migration is additive. Deploy the gateway before telling users about short
names; an old gateway returns "not registered" for an alias, which is the
current behaviour.

---

## Verification

```bash
make dev-minimal
export DALSTON_API_KEY=...   # existing key from .env

# Alias resolves; response carries the canonical id
curl -s http://localhost:8000/v1/models/whisper-large-v3 \
  -H "Authorization: Bearer $DALSTON_API_KEY" | jq -e '.id == "Systran/faster-whisper-large-v3"'

# Full id still works
curl -sf http://localhost:8000/v1/models/Systran/faster-whisper-large-v3 \
  -H "Authorization: Bearer $DALSTON_API_KEY" > /dev/null && echo PASS

# Unknown name suggests alternatives
curl -s http://localhost:8000/v1/models/whisper-turbp \
  -H "Authorization: Bearer $DALSTON_API_KEY" | jq '.'

# CLI
dalston pull whisper-turbo
dalston transcribe tests/audio/test_merged.wav --model whisper-turbo --format json | jq -e '.text | length > 0'

python scripts/validate_model_aliases.py
```

---

## Checkpoint

- [x] Every catalog YAML has at least one alias that passes the naming rules
- [x] ~~`model_aliases` migration applies on PostgreSQL and SQLite~~ (no table; see implementation notes)
- [x] `dalston/catalog/aliases.py` is the only place aliases are interpreted
- [x] Model routes, native batch and native realtime accept aliases
- [x] Model list endpoint returns aliases without an N+1 query
- [x] `dalston pull <short-name>` works; `dalston models list` shows short names
- [x] `fast`, `balanced`, `accurate` resolve; CLI default uses one of them
- [ ] `whisper-turbo` added by YAML alone, with measured RTF (added by YAML alone; RTF not measured)
- [x] Alias validation runs in CI
