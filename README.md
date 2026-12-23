# docket-evalkit

**Evidence, not a number.**

The [docket registry](https://github.com/ilkerhalil/agent-registry) requires every eval result to carry
`total_cases`, `dataset_hash`, `harness_version` and timezone-aware timestamps, and it verifies the
signature on promotion. It does **not** run evaluations — so those fields are whatever the team's
script happened to write.

docket-evalkit produces them:

```
dataset.jsonl ──► canonical hash ──► harness run ──► per-case evidence
                                              │
                                              └─► signed result ──► registry :validate
```

- **The dataset hash is canonical.** Cases are sorted by id and hashed as canonical JSON, so ordering
  and whitespace do not change the digest — but one changed case does.
- **The harness version is required.** Two runs with different harnesses are not comparable, and the
  regression gate says so instead of comparing them.
- **A crashing case is a failed case.** Nothing is silently skipped, so `success_rate` is always over
  cases that actually ran.
- **The result is validated by the registry's own validator** (`docket.eval_result`) and signed
  with its own attestation helper before it is written. docket-evalkit does not invent a schema.

## Install

```bash
pip install docket-evalkit
```

`0.1.2` is on PyPI, published by tag from this repository. It depends on
`docket-sdk` and the standard library.

## Regression gate: three questions, not one average

```bash
docket-evalkit run   --dataset cases.jsonl --target app.triage:run \
              --harness-version docket-evalkit-0.1.0 --suite triage \
              --out result.json --baseline baseline.json
docket-evalkit check --result result.json --baseline baseline.json --max-drop 0.02
```

```
triage: 3/4 cases (0.7500) · dataset sha256:6f356b2d79… · harness docket-evalkit-0.1.0
  · per-case evidence: /tmp/result.cases.jsonl (sha256:0a1b07bfc0…)
  ✗ triage-004: motor
```

Same run against a baseline, and the gate closes:

```
triage: 3/4 cases (0.7500) · dataset sha256:6f356b2d79… · harness docket-evalkit-0.1.0
  ✗ triage-004: motor
[FAIL] regression gate
  · success_rate delta -0.2500
  · new failures 1 · fixed 0 · missing 0
  ! success_rate dropped by 0.2500 (baseline 1.0000 → current 0.7500, limit 0.0200)
  ! cases that used to pass now fail: ['triage-004']
```

Signed, then verified with the registry's own helper:

```
$ docket-evalkit run ... --sign-key-env REGISTRY_EVAL_KEY
$ verify_attestation(payload, HmacSigner("dev-eval-key"), required=True)
signature verified by the registry helper: sha256:f0bebe38ffe60810ac2…
registry validator: 0.75 4 cases
```

```bash
docket-evalkit run ... --sign-ed25519-key eval.pem --sign-kid eval-1   # asymmetric evidence
docket-evalkit check ... --trace-url 'https://traces.example/trace/{trace_id}'
```

A target that returns a dict may add `trace_id`, `cost_usd` and `failed_checks`. They are written
to the per-case file only, shown next to each newly broken case, and never change the gate.

A gate that only looks at `success_rate` misses the common case: one case fixed, another broken, the
average unchanged. So the comparison also fails on *any* case that used to pass, on a shrinking
dataset (`missing cases`), and on a changed dataset or harness unless you explicitly allow it.

## Dataset format

JSONL, one case per line; `id` and `input` are required, `id` must be unique:

```json
{"id": "case-1", "suite": "core", "input": {"answer": "motor hasarı"}, "expected": "motor"}
{"id": "case-2", "suite": "adversarial", "input": {"answer": "kaza"}, "expected": "motor"}
```

`suite` decides which bucket the case lands in for the registry's `suites` map; the case counts always
add up to `total_cases`.

## Target contract

`--target module:function` is called with a `Case` and returns one of:

- `True` / `False`
- `(passed, output)`
- `{"passed": bool, "output": ..., "error": ...}`

A raised exception is recorded as a failure with its type and message. Timeouts are per call; a timed
out case fails. Python cannot kill a running thread, so a hung target keeps its thread alive — put a
timeout inside network calls as well. At most `2 × --workers` calls may be alive; if hung calls fill
that limit the run stops and writes no evidence.

## Parallel and repeated runs

`--workers N` runs cases in parallel (the target must be thread-safe); result order and numbers do
not change. `--repeat k` runs each case `k` times and passes it only if every attempt passes;
`--repeat-tag critical` limits this to cases with that tag. The case file records
`passed_attempts`, the result records `repeat`, `repeat_tag` and `total_attempts`
(`total_cases` still counts cases), and results with different repeat settings are not comparable.

## Which version was tested

`--subject-manifest manifest.yaml` computes `manifest_hash` (and `package_digest`, if the manifest
has one) and writes a signed `subject` block. `check` prints the version behind each result.

## Signing

```bash
REGISTRY_EVAL_KEY=... docket-evalkit run ... --sign-key-env REGISTRY_EVAL_KEY
uv run python -c "
import json; from docket.eval_attestation import verify_attestation
from docket.signers import HmacSigner
payload = json.load(open('result.json'))
verify_attestation(payload, HmacSigner('...'), required=True); print('signature ok')"
```

The signature covers the canonical payload minus the `attestation` key, so editing a number after
signing invalidates it — the same rule the registry applies at promotion.

## From production traces

`docket-runner` can journal every run (`task`, `output`, `status`). docket-evalkit drafts a dataset from it —
and stops there, on purpose:

```
$ docket-evalkit import-traces --journal runs.jsonl --labels labels.json --out cases.jsonl
imported 2 case(s) from 3 run(s) · 1 labelled · 1 unlabelled · 1 failed run(s) skipped
  ! 1 case(s) have no expected value: they can be run, but they cannot pass until a human labels them
  · dataset sha256:466815b70a2a… → cases.jsonl
```

- Only `status: "ok"` runs become cases; a failed run has no output to grade.
- **The expected value is never inferred from the model's own answer** — that would make the eval
  agree with the thing it is supposed to check. Labels come from a `{run_id: expected}` file.
- Unlabelled cases are counted, surfaced, and (with `--fail-on-unlabeled`) rejected by CI.

## What it does not do

- **No model calls.** docket-evalkit runs *your* target; wiring an agent, a runner or a judge is your code.
  In this suite the target is usually `AgentRunner.run(...)` from
  [docket-runner](https://github.com/ilkerhalil/agent-runner).
- **No automatic labelling.** Traces become *candidates*; a human decides what correct means.
- **No upload.** It writes a result file; `POST /v1/agents/{tenant}/{name}/versions/{v}:validate`
  stays an explicit step in the pipeline.

## Status

34 tests, 92% line coverage, registry-compatible by construction. `uv run pytest`,
`uv run ruff check .`, `uv run mypy src`.

## PyPI

Distribution name: **`docket-evalkit`** (import `docket_evalkit`, CLI `docket-evalkit`); `0.1.0` is
on the index, published by tag from this repository. Depends on `docket-sdk>=0.3.0,<0.4`, PyYAML and nothing else beyond the standard library.

Publishing is OIDC-only: `publish.yml` runs on a `v*` tag with `environment: pypi`, and its preflight
stops early — with the owner's name — when that version already exists. No token in the repo.

