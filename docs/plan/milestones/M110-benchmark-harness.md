# M110: Benchmark Harness

|                    |                                                              |
| ------------------ | ------------------------------------------------------------ |
| **Goal**           | Replace estimated accuracy and speed figures with measured ones, produced by one command anyone can run |
| **Duration**       | 3–4 days                                                     |
| **Dependencies**   | M106 (Truthful First Run), M108 (Short Model Names)          |
| **Deliverable**    | `dalston bench run` and `dalston bench report`, a results format, a published table for the CPU Whisper models, tests |
| **Status**         | Completed                                                    |

## User Story

> *"As someone choosing a speech model, I want to see how accurate and how fast each one is on hardware like mine, so that I pick by evidence instead of by reputation."*

---

## Outcomes

| Scenario | Current | After M110 |
| -------- | ------- | ---------- |
| "Which model should I use?" | Catalog YAMLs carry `rtf_cpu` / `rtf_gpu` figures of unknown origin; the performance guide is marked as estimates; there is no accuracy figure anywhere | A table of WER and RTF per model, each row with its dataset, hardware and date |
| Adding a model | A YAML file with speed numbers copied from the model card | A YAML file plus `dalston bench run <name>`, which adds a row |
| "Is it that fast on my machine?" | No way to check | `dalston bench run whisper-turbo --label my-laptop` |
| A change that makes transcription slower or worse | Nobody notices | Rerun the benchmark; the result files are diffable |

---

## Motivation

Dalston's claim is that it is the easy way to run open speech models. People choosing between those models, and between Dalston and something else, ask two questions: how accurate, and how fast. Today the repository answers with numbers nobody measured. `docs/guides/50-performance-and-rtf.md` says so in its first line.

Four engine milestones are waiting (M96 to M99). Each should arrive with a measured row in a table, and that needs the table and the tool first.

---

## Architecture

```
dalston bench run <models>
        │
        ├─ dataset ── Hugging Face (Parquet) ──▶ ~/.dalston/bench/<name>/audio/*.flac
        │                                         + index.jsonl (id, audio, reference)
        │
        ├─ for each model, each utterance:
        │       SDK ──▶ gateway (local or remote) ──▶ engine
        │       time the request; score the text against the reference
        │
        └─ docs/benchmarks/results/<model>--<dataset>--<label>.json

dalston bench report --page docs/benchmarks/README.md
        └─ rewrites the generated table from the result files
```

The harness is a client of the API. It measures what a user of the server gets, on any deployment, and needs no access to engine internals.

---

## Steps

### 110.1: Scoring

**Files modified:**

- `cli/dalston_cli/bench/wer.py` *(new)*

**Deliverables:**

Word error rate from a minimum-edit alignment, split into substitutions, deletions and insertions, summed over the dataset (not averaged per utterance).

WER depends on text normalisation, so the normaliser is named (`basic-en-v1`) and the name is stored in every result. It lowercases, folds accents, strips punctuation, splits hyphens and expands five abbreviations (`mr`, `mrs`, `dr`, `st`, `&`). It does not rewrite numbers.

---

### 110.2: Datasets

**Files modified:**

- `cli/dalston_cli/bench/datasets.py` *(new)*
- `cli/pyproject.toml` — `bench` extra (`pyarrow`, `huggingface-hub`)

**Deliverables:**

| Dataset | Contents | Use |
| ------- | -------- | --- |
| `librispeech-test-clean` | 2,620 utterances, 5.4 hours, read English, CC BY 4.0 | Published numbers |
| `librispeech-dummy` | 73 utterances | Checking the harness |
| A JSON-lines manifest | Your own audio and references | Your own domain |

Datasets are downloaded once to `~/.dalston/bench/`. `--limit N` takes the first N utterances by id, so two runs with the same limit use the same audio.

---

### 110.3: Runner

**Files modified:**

- `cli/dalston_cli/bench/runner.py` *(new)*
- `sdk/dalston_sdk/types.py`, `client.py` — `Job.model`, `Job.audio_duration_seconds`

**Deliverables:**

One utterance at a time. Time is measured around the whole API request. The first utterance is transcribed once beforehand and not counted, which keeps model download and load out of the figure. Any failed transcription fails the run: a benchmark with missing utterances is not a measurement.

RTF is total processing time over total audio time. Median and 90th-percentile per-utterance RTF are recorded as well.

---

### 110.4: Results and report

**Files modified:**

- `cli/dalston_cli/bench/report.py` *(new)*
- `cli/dalston_cli/commands/bench.py` *(new)*, `cli/dalston_cli/main.py`
- `docs/benchmarks/README.md` *(new)*, `docs/benchmarks/results/*.json` *(new)*

**Deliverables:**

One JSON file per model, dataset and hardware label, holding the scores, the subset used, the hardware, the device, the date and the normaliser name. `dalston bench report --page` regenerates the table between two markers in the page; `--check` fails if the page is stale.

A required `--label` names the machine. Results from different machines are never mixed in one table.

---

### 110.5: First published results

**Deliverables:**

The four Whisper models that run on the CPU-only local server (`whisper-tiny`, `whisper-base`, `whisper-small`, `whisper-turbo`), 200 utterances each, on the 4-core VM this was built on.

---

## Non-Goals

- **GPU and non-Whisper results** — they need hardware this milestone did not have. The tool supports them (`--device`, `--hardware`); the rows arrive with M96 to M99 and whoever runs it on a GPU.
- **Writing measured RTF back into the catalog YAMLs** — the catalog has one `rtf_cpu` per model and a measured figure belongs to one machine. Reconciling the two is part of the single-manifest work.
- **Concurrency and throughput under load** — `tests/benchmarks/test_mixed_load.py` covers load; this measures one request at a time.
- **A full English normaliser** (numbers, dates, spelling variants) — it would make figures comparable with published leaderboards, and is worth doing as `v2` with a new normaliser name.
- **Languages other than English, noisy or conversational audio** — the manifest option covers them today; named datasets can be added.
- **Running the benchmark in CI** — it takes minutes to hours and shared runners make timing meaningless. CI runs the unit tests.

---

## Verification

```bash
pip install "dalston-cli[local,bench]"

# A quick run
dalston bench run whisper-tiny --dataset librispeech-dummy --limit 20 --label my-machine --output /tmp/bench
dalston bench report --results /tmp/bench

# The published table matches the result files
dalston bench report --page docs/benchmarks/README.md --check

pytest tests/unit/test_bench.py -q
```

---

## Checkpoint

- [x] WER with error breakdown, named normaliser
- [x] LibriSpeech test-clean downloaded and cached; manifest option for own data
- [x] Runner measures through the API, excludes warm-up, fails on any failed utterance
- [x] Result files and generated table; `--check` for staleness
- [x] Measured rows for the CPU Whisper models
- [ ] GPU rows (needs a GPU)
