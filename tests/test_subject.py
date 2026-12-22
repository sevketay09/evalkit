"""EVK-01: the evidence says which version was tested."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from docket import AgentManifest
from docket.eval_attestation import EvalAttestationError, verify_attestation
from docket.signers import HmacSigner

from docket_evalkit.cli import main

DIGEST = "sha256:" + "a" * 64
MANIFEST = {
    "agent": "claim-triage",
    "version": "2.3.1",
    "owner": "claims",
    "tenant": "acme",
    "purpose": "Routes synthetic claim notices",
    "model_policy": {
        "primary": "small-classifier",
        "budget_usd_per_task": 0.004,
        "max_latency_p95_ms": 2500,
    },
    "evals": {"suite": "triage", "min_success_rate": 0.5},
    "sla": {"availability": 99.5, "fallback": "human queue"},
}


def _manifest_file(tmp_path: Path, **extra: str) -> Path:
    path = tmp_path / f"manifest-{extra.get('version', 'x')}.yaml"
    path.write_text(json.dumps({**MANIFEST, **extra}), encoding="utf-8")  # JSON is YAML
    return path


def _run(dataset_file: Path, out: Path, *options: str) -> int:
    return main(
        [
            "run",
            "--dataset",
            str(dataset_file),
            "--target",
            "tests.targets:always_pass",
            "--harness-version",
            "h",
            "--out",
            str(out),
            *options,
        ]
    )


def test_subject_is_computed_from_the_manifest_and_signed(
    dataset_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVAL_KEY", "k")
    manifest = _manifest_file(tmp_path, package_digest=DIGEST)
    out = tmp_path / "r.json"

    code = _run(
        dataset_file, out, "--subject-manifest", str(manifest), "--sign-key-env", "EVAL_KEY"
    )

    assert code == 0
    payload = json.loads(out.read_text())
    expected = AgentManifest.model_validate({**MANIFEST, "package_digest": DIGEST}).sha256()
    assert payload["subject"] == {
        "agent": "claim-triage",
        "version": "2.3.1",
        "manifest_hash": expected,
        "package_digest": DIGEST,
    }
    assert payload["package_digest"] == DIGEST
    verify_attestation(payload, HmacSigner("k"), required=True)
    payload["subject"]["manifest_hash"] = "sha256:" + "b" * 64
    with pytest.raises(EvalAttestationError):
        verify_attestation(payload, HmacSigner("k"), required=True)


def test_without_the_option_the_output_is_unchanged(dataset_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "r.json"

    assert _run(dataset_file, out) == 0

    assert set(json.loads(out.read_text())) == {
        "suite",
        "success_rate",
        "total_cases",
        "dataset_hash",
        "harness_version",
        "started_at",
        "finished_at",
        "suites",
        "unlabeled_cases",
    }


@pytest.mark.parametrize("content", ["agent: [", "agent: x", "- a\n- b"])
def test_an_unusable_manifest_stops_before_the_run(
    dataset_file: Path, tmp_path: Path, content: str, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = tmp_path / "bad.yaml"
    manifest.write_text(content, encoding="utf-8")
    out = tmp_path / "r.json"

    assert _run(dataset_file, out, "--subject-manifest", str(manifest)) == 2
    assert not out.exists()
    assert "subject manifest" in capsys.readouterr().err


def test_a_typed_digest_cannot_contradict_the_manifest(dataset_file: Path, tmp_path: Path) -> None:
    manifest = _manifest_file(tmp_path, package_digest=DIGEST)
    out = tmp_path / "r.json"

    code = _run(
        dataset_file,
        out,
        "--subject-manifest",
        str(manifest),
        "--package-digest",
        "sha256:" + "c" * 64,
    )

    assert code == 2
    assert not out.exists()


def test_check_names_the_version_behind_each_result(
    dataset_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = tmp_path / "old.json"
    new = tmp_path / "new.json"
    _run(dataset_file, old, "--subject-manifest", str(_manifest_file(tmp_path)))
    _run(dataset_file, new)
    capsys.readouterr()

    assert main(["check", "--result", str(new), "--baseline", str(old)]) == 0

    out = capsys.readouterr().out
    assert "baseline: claim-triage@2.3.1 (manifest sha256:" in out
    assert "current: version not recorded" in out
