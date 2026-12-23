"""Trace links, failed checks and cost in the case evidence; Ed25519-signed results."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from docket.eval_attestation import verify_attestation
from docket.signers import Ed25519Signer

from docket_evalkit import Harness, build_result
from docket_evalkit.cli import main
from docket_evalkit.dataset import Case, Dataset
from docket_evalkit.result import write_cases

DATASET = Dataset("d", (Case(id="c1", input={"q": 1}), Case(id="c2", input={"q": 2})))
EXTRA = {"trace_id": "4bf92f3577b34da6", "cost_usd": 0.25, "failed_checks": ["schema: no\nx"]}


def _run(target: Any, **kwargs: Any) -> Any:
    return Harness("h1").run(DATASET, target, **kwargs)


def _rows(tmp_path: Path, record: Any) -> list[dict]:
    path, _ = write_cases(record, tmp_path / "r.cases.jsonl")
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_the_extra_fields_go_to_the_case_file_only(tmp_path: Path) -> None:
    plain = _run(lambda case: {"passed": True})
    rich = _run(lambda case: {"passed": True, **EXTRA})

    row = _rows(tmp_path, rich)[0]
    assert row["trace_id"] == EXTRA["trace_id"]
    assert row["cost_usd"] == 0.25
    assert row["failed_checks"] == ["schema: no x"]
    assert not EXTRA.keys() & _rows(tmp_path, plain)[0].keys()

    a, b = build_result(plain), build_result(rich)
    for name in ("started_at", "finished_at"):
        a.pop(name), b.pop(name)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


@pytest.mark.parametrize(
    "extra",
    [
        {"trace_id": "a b) [x](y"},
        {"trace_id": 5},
        {"cost_usd": -1},
        {"cost_usd": float("nan")},
        {"cost_usd": True},
        {"failed_checks": "schema"},
    ],
)
def test_unusable_values_are_left_out(tmp_path: Path, extra: dict) -> None:
    row = _rows(tmp_path, _run(lambda case: {"passed": False, **extra}))[0]
    assert not extra.keys() & row.keys()


def test_cost_adds_up_over_attempts(tmp_path: Path) -> None:
    record = _run(lambda case: {"passed": True, "cost_usd": 0.5}, repeat=3)
    assert _rows(tmp_path, record)[0]["cost_usd"] == 1.5


def _evidence(tmp_path: Path, name: str, broken: bool, extra: dict) -> Path:
    record = _run(lambda case: {"passed": not (broken and case.id == "c1"), **extra})
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(build_result(record)))
    write_cases(record, path.with_suffix(".cases.jsonl"))
    return path


def _check(capsys: pytest.CaptureFixture[str], *argv: Any) -> tuple[int, str]:
    code = main(["check", *map(str, argv)])
    return code, capsys.readouterr().out


def test_check_links_a_broken_case_to_its_trace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    baseline = _evidence(tmp_path, "base", False, {"cost_usd": 0.1})
    current = _evidence(tmp_path, "new", True, EXTRA)
    args = ("--result", current, "--baseline", baseline)

    code, out = _check(capsys, *args, "--trace-url", "https://traces.invalid/t/{trace_id}")

    assert code == 1
    assert (
        "  ✗ c1: trace https://traces.invalid/t/4bf92f3577b34da6 · failed checks: schema: no x"
    ) in out.splitlines()
    assert "  ✗ c2" not in out
    assert "cost 0.5000 USD (+0.3000)" in out
    assert "  ✗ c1: trace 4bf92f3577b34da6 ·" in _check(capsys, *args)[1]


def test_cost_and_duration_never_block(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    baseline = _evidence(tmp_path, "base", False, {"cost_usd": 0.001})
    current = _evidence(tmp_path, "new", False, {"cost_usd": 100.0})

    code, out = _check(capsys, "--result", current, "--baseline", baseline)

    assert code == 0
    assert "cost 200.0000 USD (+199.9980)" in out
    assert "duration " in out


def test_a_trace_url_without_the_placeholder_is_refused(tmp_path: Path) -> None:
    result = _evidence(tmp_path, "r", False, {})
    args = ["check", "--result", str(result), "--baseline", str(result)]
    with pytest.raises(SystemExit):
        main([*args, "--trace-url", "https://traces.invalid/"])


# -- Ed25519 -----------------------------------------------------------------


def _key(tmp_path: Path) -> Path:
    path = tmp_path / "eval.pem"
    path.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


def _run_args(tmp_path: Path, *extra: str) -> list[str]:
    cases = tmp_path / "cases.jsonl"
    cases.write_text(json.dumps({"id": "c1", "input": {"q": 1}}) + "\n")
    return [
        "run",
        f"--dataset={cases}",
        "--target=tests.targets:always_pass",
        "--harness-version=h1",
        f"--out={tmp_path / 'out.json'}",
        *extra,
    ]


def test_a_result_signed_with_ed25519_verifies_with_the_public_key(tmp_path: Path) -> None:
    key = _key(tmp_path)

    assert main(_run_args(tmp_path, f"--sign-ed25519-key={key}", "--sign-kid=eval-1")) == 0

    payload = json.loads((tmp_path / "out.json").read_text())
    assert payload["attestation"]["signature"].startswith("ed25519:eval-1:")
    public = Ed25519Signer(private_key_path=key, kid="eval-1").verify_keys
    verify_attestation(payload, Ed25519Signer(verify_keys=public), required=True)


@pytest.mark.parametrize(
    "extra",
    [
        ["--sign-ed25519-key=KEY"],
        ["--sign-kid=eval-1"],
        ["--sign-ed25519-key=KEY", "--sign-kid=a:b"],
        ["--sign-ed25519-key=KEY", "--sign-kid=eval-1", "--sign-key-env=HOME"],
        ["--sign-ed25519-key=missing.pem", "--sign-kid=eval-1"],
    ],
)
def test_a_half_configured_signer_writes_no_result(tmp_path: Path, extra: list[str]) -> None:
    key = str(_key(tmp_path))
    argv = _run_args(tmp_path, *[item.replace("KEY", key) for item in extra])

    try:
        assert main(argv) != 0
    except SystemExit as exc:
        assert exc.code != 0
    assert not (tmp_path / "out.json").exists()
