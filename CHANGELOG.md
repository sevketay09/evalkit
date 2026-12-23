# Changelog

Both releases are published from this repository by tag (`v*`) through PyPI's trusted publisher.

## Unreleased

- A target may return `trace_id`, `cost_usd` and `failed_checks`. They go to the per-case file only;
  the signed summary does not change. `check` and `run --baseline` print trace and failed checks of
  each newly broken case (`--trace-url 'https://…/{trace_id}'` makes it a link) and compare cost and
  duration, which never block.
- `run --sign-ed25519-key <pem> --sign-kid <id>` signs the evidence with Ed25519. HMAC
  (`--sign-key-env`) stays the default.
- `run --workers N`, `--repeat k` and `--repeat-tag`: parallel and repeated runs.
- `run --subject-manifest`: signed `subject` block (`manifest_hash`, `package_digest`); `check`
  prints the tested versions.
- A timed-out case no longer blocks the run until its call returns; live calls are capped.
- Needs `docket-sdk` 0.3 and PyYAML.

## 0.1.4

- `run --package-digest <sha256:…>` records the evaluated agent package's content digest in the
  signed evidence (`package_digest` extra). The registry can now refuse eval evidence produced
  for different prompt/skill content than the manifest's `content_digest`.

## 0.1.3

- **Fix: signing with extras produced an invalid attestation.** `build_result` added
  `unlabeled_cases` after computing the attestation, so `signed_hash` no longer matched the
  payload and the registry rejected it with `attestation does not cover this payload`. Extras
  are now applied before signing; a regression test verifies a signed payload with extras.

## 0.1.2

- **Follows `docket-sdk` 0.2.0.** The dependency was pinned to `<0.2`, which made a pip install of
  this package beside `docket-server` 0.9+ resolve the old SDK and an older server. It now requires
  `docket-sdk>=0.2.0,<0.3`; the 34 tests pass against 0.2.0.

## 0.1.1

Metadata only — no code change. The 0.1.0 uploads carried no project links, so an installer
landing on PyPI had no path back to the source, the issues, or the docs. Added `[project.urls]`,
classifiers, keywords, and this file.

## 0.1.0

First public release. Eval harness that produces the evidence the gate accepts: content-addressed dataset, pinned harness, regression gate.
