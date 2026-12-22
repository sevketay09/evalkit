"""EVK-02: parallel and repeated runs."""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from docket_evalkit import Harness, HarnessError, build_result, compare
from docket_evalkit.cli import main
from docket_evalkit.dataset import Case, Dataset

VOLATILE = {"started_at", "finished_at"}


def _dataset(count: int = 4, tagged: tuple[str, ...] = ()) -> Dataset:
    cases = tuple(
        Case(id=f"c{i}", input={"i": i}, tags=("critical",) if f"c{i}" in tagged else ())
        for i in range(count)
    )
    return Dataset(name="d", cases=cases)


def _flaky(fail_on_attempt: int) -> Any:
    calls: Counter[str] = Counter()
    lock = threading.Lock()

    def target(case: Case) -> bool:
        with lock:
            calls[case.id] += 1
            return calls[case.id] != fail_on_attempt

    target.calls = calls  # type: ignore[attr-defined]
    return target


def test_workers_run_cases_concurrently_and_keep_the_order() -> None:
    barrier = threading.Barrier(4, timeout=5)

    def target(case: Case) -> bool:
        barrier.wait()  # breaks unless four cases are in flight at once
        time.sleep(0.04 * (4 - case.input["i"]))  # the last case finishes first
        return case.id != "c2"

    record = Harness("h").run(_dataset(), target, workers=4)

    assert [c.case_id for c in record.cases] == ["c0", "c1", "c2", "c3"]
    assert record.passed == 3


def test_one_worker_one_attempt_gives_todays_result() -> None:
    target = lambda case: (case.id != "c1", case.id)  # noqa: E731
    plain = build_result(Harness("h").run(_dataset(), target))
    explicit = build_result(Harness("h").run(_dataset(), target, workers=1, repeat=1))
    parallel = build_result(Harness("h").run(_dataset(), target, workers=3))

    def stable(payload: dict) -> dict:
        return {k: v for k, v in payload.items() if k not in VOLATILE}

    assert stable(plain) == stable(explicit) == stable(parallel)
    assert not {"repeat", "repeat_tag", "total_attempts"} & set(plain)
    assert "attempts" not in Harness("h").run(_dataset(), target).cases[0].to_json()


def test_a_flaky_case_fails_and_says_how_often_it_passed() -> None:
    target = _flaky(fail_on_attempt=2)

    record = Harness("h").run(_dataset(3), target, repeat=3)
    payload = build_result(record)

    assert record.passed == 0
    assert record.cases[0].to_json()["passed_attempts"] == 2
    assert record.cases[0].to_json()["attempts"] == 3
    assert payload["total_cases"] == 3  # cases, not attempts
    assert payload["total_attempts"] == 9
    assert payload["repeat"] == 3


def test_only_tagged_cases_repeat() -> None:
    target = _flaky(fail_on_attempt=99)

    record = Harness("h").run(_dataset(3, tagged=("c1",)), target, repeat=4, repeat_tag="critical")

    assert target.calls == {"c0": 1, "c1": 4, "c2": 1}
    assert record.total_attempts == 6
    assert build_result(record)["repeat_tag"] == "critical"


def test_a_repeat_tag_that_matches_nothing_is_an_error() -> None:
    with pytest.raises(HarnessError, match="no case is tagged"):
        Harness("h").run(_dataset(), lambda c: True, repeat=3, repeat_tag="kritik")


@pytest.mark.parametrize("kwargs", [{"workers": 0}, {"repeat": 0}])
def test_counts_must_be_positive(kwargs: dict[str, int]) -> None:
    with pytest.raises(HarnessError):
        Harness("h").run(_dataset(), lambda c: True, **kwargs)


@pytest.mark.parametrize(
    ("baseline", "current"),
    [
        ({}, {"repeat": 3}),
        ({"repeat": 3}, {"repeat": 5}),
        ({"repeat": 3}, {"repeat": 3, "repeat_tag": "critical"}),
    ],
)
def test_results_with_different_repeat_settings_are_not_comparable(
    baseline: dict, current: dict
) -> None:
    report = compare(baseline, current)

    assert not report.passed
    assert "repeat" in report.reasons[0]
    assert compare(current, current).passed


def test_hung_calls_are_bounded_and_warned(capsys: pytest.CaptureFixture[str]) -> None:
    release = threading.Event()
    started: list[str] = []

    def target(case: Case) -> bool:
        started.append(case.id)
        release.wait(5)
        return True

    harness = Harness("h", timeout_s=0.05)
    harness.slot_wait_s = 0.1
    try:
        with pytest.raises(HarnessError, match="still running"):
            harness.run(_dataset(20), target, workers=2)
        assert len(started) == 4  # never more than twice the workers
        assert "still running" in capsys.readouterr().err
    finally:
        release.set()


def test_a_timed_out_case_does_not_block_the_run() -> None:
    release = threading.Event()

    def target(case: Case) -> bool:
        if case.id == "c0":
            release.wait(5)
        return True

    began = time.perf_counter()
    try:
        record = Harness("h", timeout_s=0.05).run(_dataset(3), target)
    finally:
        release.set()

    assert [c.passed for c in record.cases] == [False, True, True]
    assert record.cases[0].error == "timeout after 0.05s"
    assert time.perf_counter() - began < 2


def test_cli_reports_the_flaky_case_in_run_and_check(
    dataset_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "r.json"
    base = tmp_path / "base.json"
    common = ["run", "--dataset", str(dataset_file), "--harness-version", "h", "--repeat", "3"]
    assert main([*common, "--target", "tests.targets:always_pass", "--out", str(base)]) == 0

    code = main([*common, "--workers", "4", "--target", "tests.targets:flaky", "--out", str(out)])

    assert code == 0
    assert "case-2: 2 of 3 attempts passed" in capsys.readouterr().out
    assert main(["check", "--result", str(out), "--baseline", str(base)]) == 1
    assert "case-2: 2 of 3 attempts passed" in capsys.readouterr().out
    assert json.loads(out.read_text())["total_cases"] == 4
