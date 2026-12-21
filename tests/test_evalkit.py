"""Dataset hash'i, harness davranışı, registry uyumu ve regresyon kapısı."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from docket.eval_attestation import verify_attestation
from docket.eval_result import EvalEvidenceError, parse_eval_result
from docket.signers import HmacSigner

from docket_evalkit import DatasetError, Harness, build_result, canonical_hash, compare, load_cases
from docket_evalkit.cli import main
from docket_evalkit.dataset import Case, load_dataset
from docket_evalkit.result import ResultError, write_cases

# -- dataset -----------------------------------------------------------------


def test_hash_is_independent_of_order_and_formatting(dataset_file: Path) -> None:
    original = load_dataset(dataset_file)
    lines = [
        json.loads(line) for line in dataset_file.read_text().splitlines() if line.startswith("{")
    ]
    shuffled = dataset_file.with_name("shuffled.jsonl")
    shuffled.write_text("\n".join(json.dumps(case) for case in reversed(lines)) + "\n")

    assert load_dataset(shuffled).hash == original.hash


def test_hash_changes_when_a_case_changes(dataset: Any) -> None:
    cases = list(dataset.cases)
    cases[0] = Case(id=cases[0].id, input={"answer": "different"}, expected="motor")
    assert canonical_hash(cases) != dataset.hash


def test_duplicate_ids_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "dupes.jsonl"
    row = {"id": "a", "input": {"x": 1}}
    path.write_text(json.dumps(row) + "\n" + json.dumps(row) + "\n")

    with pytest.raises(DatasetError, match="duplicates id"):
        load_dataset(path)


def test_missing_input_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text(json.dumps({"id": "a"}) + "\n")
    with pytest.raises(DatasetError, match="needs an object 'input'"):
        load_dataset(path)


def test_empty_dataset_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "empty.jsonl"
    path.write_text("# nothing here\n")
    with pytest.raises(DatasetError, match="empty"):
        load_dataset(path)


# -- harness -----------------------------------------------------------------


def test_harness_records_pass_fail_and_suites(dataset: Any) -> None:
    record = Harness("evalkit-0.1.0").run(
        dataset, lambda case: case.expected == case.input["answer"]
    )

    assert record.total == 4
    assert record.passed == 2
    assert record.success_rate == 0.5
    assert {case.suite for case in record.cases} == {"core", "adversarial"}


def test_crashing_target_is_a_failure_not_an_abort(dataset: Any) -> None:
    record = Harness("evalkit-0.1.0").run(dataset, lambda case: _boom(case))
    assert record.passed == 0
    assert all("RuntimeError: boom" in (case.error or "") for case in record.cases)


def _boom(case: Any) -> bool:
    raise RuntimeError(f"boom {case.id}")


def test_timeout_marks_the_case_failed(dataset: Any) -> None:
    record = Harness("evalkit-0.1.0", timeout_s=0.01).run(dataset, lambda case: _sleep())
    assert record.passed == 0
    assert "timeout after" in (record.cases[0].error or "")


def _sleep() -> bool:
    import time

    time.sleep(0.2)
    return True


def test_target_may_return_a_tuple_or_a_dict(dataset: Any) -> None:
    tuple_record = Harness("v1").run(
        dataset.cases[:1] and _one_case_dataset(dataset), lambda c: (True, "ok")
    )
    dict_record = Harness("v1").run(
        _one_case_dataset(dataset), lambda c: {"passed": False, "output": "no", "error": "mismatch"}
    )
    assert tuple_record.cases[0].output == "ok"
    assert dict_record.cases[0].passed is False
    assert dict_record.cases[0].error == "mismatch"


def _one_case_dataset(dataset: Any):
    from docket_evalkit.dataset import Dataset

    return Dataset(name="one", cases=(dataset.cases[0],))


def test_harness_requires_a_version(dataset: Any) -> None:
    with pytest.raises(ValueError, match="harness version is required"):
        Harness("")


# -- result: registry uyumu --------------------------------------------------


def test_result_is_accepted_by_the_registry_validator(dataset: Any) -> None:
    record = Harness("evalkit-0.1.0").run(dataset, lambda case: True)
    payload = build_result(record, threshold=0.9)

    parsed = parse_eval_result(payload)
    assert parsed.total_cases == 4
    assert parsed.success_rate == 1.0
    assert sum(suite.total_cases for suite in parsed.suites.values()) == 4
    assert parsed.dataset_hash == dataset.hash


def test_signed_result_verifies_with_the_registry_verifier(dataset: Any) -> None:
    signer = HmacSigner("eval-key-with-enough-entropy")
    record = Harness("evalkit-0.1.0").run(dataset, lambda case: True)
    payload = build_result(record, signer=signer)

    verify_attestation(payload, HmacSigner("eval-key-with-enough-entropy"), required=True)

    tampered = dict(payload, success_rate=0.1)
    with pytest.raises(Exception, match="does not cover|rejected"):
        verify_attestation(tampered, signer, required=True)


def test_signed_result_with_extras_still_verifies(dataset: Any) -> None:
    signer = HmacSigner("eval-key-with-enough-entropy")
    record = Harness("evalkit-0.1.0").run(dataset, lambda case: True)
    payload = build_result(record, signer=signer, extras={"unlabeled_cases": 0})
    assert payload["unlabeled_cases"] == 0
    verify_attestation(payload, signer, required=True)


def test_zero_cases_cannot_be_evidence() -> None:
    from datetime import UTC, datetime

    from docket_evalkit.harness import RunRecord

    now = datetime.now(UTC)
    record = RunRecord(
        dataset_hash="sha256:" + "0" * 64,
        harness_version="v1",
        suite="empty",
        started_at=now,
        finished_at=now,
    )
    with pytest.raises(ResultError, match="zero cases"):
        build_result(record)


def test_unsigned_result_is_still_valid_evidence(dataset: Any) -> None:
    record = Harness("evalkit-0.1.0").run(dataset, lambda case: True)
    payload = build_result(record)
    assert "attestation" not in payload
    parse_eval_result(payload)


def test_invalid_result_is_caught_before_it_reaches_the_registry(dataset: Any) -> None:
    record = Harness("evalkit-0.1.0").run(dataset, lambda case: True)
    payload = build_result(record)
    payload["started_at"] = payload["finished_at"]

    with pytest.raises(EvalEvidenceError):
        parse_eval_result(payload)


# -- regresyon ---------------------------------------------------------------


def _result(**overrides: Any) -> dict[str, Any]:
    base = {
        "suite": "triage",
        "success_rate": 0.9,
        "total_cases": 10,
        "dataset_hash": "sha256:" + "a" * 64,
        "harness_version": "evalkit-0.1.0",
    }
    base.update(overrides)
    return base


def test_identical_results_pass() -> None:
    report = compare(_result(), _result())
    assert report.passed
    assert report.success_rate_delta == 0.0


def test_rate_drop_beyond_the_limit_fails() -> None:
    report = compare(_result(), _result(success_rate=0.85), max_drop=0.02)
    assert not report.passed
    assert "success_rate dropped" in report.reasons[0]


def test_small_drop_within_the_limit_passes() -> None:
    assert compare(_result(), _result(success_rate=0.89), max_drop=0.02).passed


def test_a_new_failure_fails_even_when_the_rate_looks_fine() -> None:
    baseline_cases = {"a": True, "b": True, "c": False}
    current_cases = {"a": True, "b": False, "c": True}
    report = compare(
        _result(), _result(), baseline_cases=baseline_cases, current_cases=current_cases
    )

    assert not report.passed
    assert report.new_failures == ["b"]
    assert report.fixed == ["c"]
    assert any("used to pass now fail" in reason for reason in report.reasons)


def test_dataset_change_fails_unless_allowed() -> None:
    other = _result(dataset_hash="sha256:" + "b" * 64)
    assert not compare(_result(), other).passed
    assert compare(_result(), other, allow_dataset_change=True).passed


def test_harness_change_is_not_comparable() -> None:
    report = compare(_result(), _result(harness_version="evalkit-0.2.0"))
    assert not report.passed
    assert "harness version changed" in report.reasons[0]


def test_missing_cases_fail_the_gate() -> None:
    report = compare(
        _result(),
        _result(),
        baseline_cases={"a": True, "b": True},
        current_cases={"a": True},
    )
    assert not report.passed
    assert report.missing_cases == ["b"]


# -- CLI ---------------------------------------------------------------------


def test_cli_run_writes_registry_ready_evidence(run: tuple[Path, Path]) -> None:
    result_file, cases_file = run
    payload = json.loads(result_file.read_text())

    parse_eval_result(payload)
    assert payload["harness_version"] == "evalkit-0.1.0"
    assert payload["dataset_hash"].startswith("sha256:")
    assert payload["total_cases"] == 4
    assert payload["success_rate"] == 0.75

    cases = load_cases(cases_file)
    assert cases == {"case-1": True, "case-2": False, "case-3": True, "case-4": True}


def test_cli_check_detects_regression_and_passes_when_clean(
    run: tuple[Path, Path], tmp_path: Path
) -> None:
    result_file, cases_file = run
    baseline = json.loads(result_file.read_text())
    baseline_file = tmp_path / "baseline.json"
    baseline_file.write_text(json.dumps(baseline))

    # Aynı sonuç: kapı açık
    assert (
        main(
            [
                "check",
                "--result",
                str(result_file),
                "--baseline",
                str(baseline_file),
                "--baseline-cases",
                str(cases_file),
                "--result-cases",
                str(cases_file),
            ]
        )
        == 0
    )

    # Bir vaka bozuldu: kapı kapalı
    broken = dict(baseline, success_rate=0.25)
    broken_file = tmp_path / "broken.json"
    broken_file.write_text(json.dumps(broken))
    assert main(["check", "--result", str(broken_file), "--baseline", str(baseline_file)]) == 1


def test_cli_hash_prints_the_canonical_digest(dataset_file: Path, capsys: Any) -> None:
    assert main(["hash", "--dataset", str(dataset_file)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("sha256:")
    assert "4 cases" in out


def test_write_cases_roundtrip(dataset: Any, tmp_path: Path) -> None:
    record = Harness("v1").run(dataset, lambda case: True)
    path, digest = write_cases(record, tmp_path / "cases.jsonl")

    assert path.exists()
    assert digest.startswith("sha256:")
    assert load_cases(path) == {case.case_id: True for case in record.cases}
