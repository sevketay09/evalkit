"""Harness: her vakayı çalıştırır, hatayı sonuç olarak yazar.

Bir vaka ya geçer ya kalır; çöken bir vaka "atlandı" sayılmaz, kalır. Böylece
`success_rate` her zaman gerçekten çalıştırılan vakaların oranıdır ve
`total_cases` dataset'ten değil koşudan gelir. Tekrarlı koşulan bir vaka ancak
bütün denemeleri geçerse geçer.

Zaman aşımı notu: Python'da bir iş parçacığı zorla durdurulamaz. Süre aşımında
vaka `timeout` hatasıyla kalır ve çağrı arka planda sürer. Hayattaki çağrı
sayısı `2 * workers` ile sınırlıdır; `slot_wait_s` içinde yer açılmazsa koşu kanıt üretmeden
durur.
"""

from __future__ import annotations

import math
import re
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

from .dataset import Case, Dataset

# It ends up in a link, so nothing that could break out of a URL or a markdown line.
TRACE_ID_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")

TargetResult = bool | tuple[bool, Any] | dict[str, Any]
Target = Callable[[Case], TargetResult]


class HarnessError(Exception):
    """Koşu yapılamadı; kanıt üretilmez."""


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    suite: str
    passed: bool
    output: Any = None
    latency_ms: float = 0.0
    error: str | None = None
    attempts: int = 1
    passed_attempts: int = 0
    # Optional, from the target; only in the per-case file, never in the signed summary.
    trace_id: str | None = None
    cost_usd: float | None = None
    failed_checks: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        row = {
            "case_id": self.case_id,
            "suite": self.suite,
            "passed": self.passed,
            "output": self.output,
            "latency_ms": round(self.latency_ms, 2),
            "error": self.error,
        }
        if self.attempts > 1:
            row |= {"attempts": self.attempts, "passed_attempts": self.passed_attempts}
        if self.trace_id is not None:
            row["trace_id"] = self.trace_id
        if self.cost_usd is not None:
            row["cost_usd"] = self.cost_usd
        if self.failed_checks:
            row["failed_checks"] = list(self.failed_checks)
        return row


@dataclass(frozen=True)
class RunRecord:
    dataset_hash: str
    harness_version: str
    suite: str
    started_at: datetime
    finished_at: datetime
    cases: tuple[CaseResult, ...] = field(default_factory=tuple)
    repeat: int = 1
    repeat_tag: str | None = None

    @property
    def total(self) -> int:
        return len(self.cases)

    @property
    def total_attempts(self) -> int:
        return sum(case.attempts for case in self.cases)

    @property
    def passed(self) -> int:
        return sum(1 for case in self.cases if case.passed)

    @property
    def success_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0


def _interpret(value: TargetResult) -> tuple[bool, Any, str | None]:
    if isinstance(value, bool):
        return value, None, None
    if isinstance(value, dict):
        return bool(value.get("passed")), value.get("output"), value.get("error")
    if isinstance(value, tuple) and len(value) == 2:
        passed, output = value
        return bool(passed), output, None
    raise TypeError(
        f"target must return bool, (bool, output) or {{'passed': bool}}: got {type(value).__name__}"
    )


def _extras(value: TargetResult) -> dict[str, Any]:
    """The optional report fields of a dict result. An unusable value is left out: these are
    for the reader and must not change whether a case passed."""
    if not isinstance(value, dict):
        return {}
    extras: dict[str, Any] = {}
    trace_id, cost, checks = (value.get(k) for k in ("trace_id", "cost_usd", "failed_checks"))
    if isinstance(trace_id, str) and TRACE_ID_RE.fullmatch(trace_id):
        extras["trace_id"] = trace_id
    if isinstance(cost, int | float) and not isinstance(cost, bool) and 0 <= cost < math.inf:
        extras["cost_usd"] = float(cost)
    if isinstance(checks, list | tuple):
        # One line each: a newline could forge a line of the report.
        extras["failed_checks"] = tuple(" ".join(str(c).split())[:200] for c in checks[:20])
    return extras


class Harness:
    def __init__(self, version: str, *, timeout_s: float = 30.0) -> None:
        if not version:
            raise ValueError("harness version is required: a run without one cannot be compared")
        self.version = version
        self.timeout_s = timeout_s
        # Sınır doluyken biten çağrıyı bekleme payı: yalnız yavaş olan hedef koşuyu durdurmasın.
        self.slot_wait_s = max(10 * timeout_s, 5.0)

    def run(
        self,
        dataset: Dataset,
        target: Target,
        *,
        suite: str | None = None,
        workers: int = 1,
        repeat: int = 1,
        repeat_tag: str | None = None,
    ) -> RunRecord:
        """`repeat_tag` verilirse yalnız o etiketli vakalar `repeat` kez koşar."""
        if workers < 1 or repeat < 1:
            raise HarnessError("workers and repeat must be at least 1")
        repeat_tag = repeat_tag if repeat > 1 else None
        if repeat_tag and not any(repeat_tag in case.tags for case in dataset.cases):
            raise HarnessError(f"no case is tagged {repeat_tag!r}; nothing would be repeated")
        started_at = datetime.now(UTC)
        slots = threading.BoundedSemaphore(2 * workers)

        def run_case(case: Case) -> CaseResult:
            times = repeat if repeat_tag is None or repeat_tag in case.tags else 1
            attempts = [self._attempt(case, target, slots) for _ in range(times)]
            # Kanıtta ilk başarısız deneme görünür.
            shown = next((a for a in attempts if not a.passed), attempts[0])
            costs = [a.cost_usd for a in attempts if a.cost_usd is not None]
            return replace(
                shown,
                attempts=times,
                passed_attempts=sum(a.passed for a in attempts),
                cost_usd=sum(costs) if costs else None,
            )

        pool = ThreadPoolExecutor(max_workers=workers)
        try:
            results = tuple(pool.map(run_case, dataset.cases))
        finally:
            pool.shutdown(cancel_futures=True)

        return RunRecord(
            dataset_hash=dataset.hash,
            harness_version=self.version,
            suite=suite or dataset.name,
            started_at=started_at,
            finished_at=datetime.now(UTC),
            cases=results,
            repeat=repeat,
            repeat_tag=repeat_tag,
        )

    def _attempt(self, case: Case, target: Target, slots: threading.Semaphore) -> CaseResult:
        if not slots.acquire(timeout=self.slot_wait_s):
            raise HarnessError(
                f"timed-out calls are still running and fill every slot; stopped at {case.id}"
            )
        outcome: Future[TargetResult] = Future()

        def call() -> None:
            try:
                outcome.set_result(target(case))
            except BaseException as exc:  # noqa: BLE001 - çağıran iş parçacığına taşınır
                outcome.set_exception(exc)
            finally:
                slots.release()

        began = time.perf_counter()
        # daemon: asılı kalan bir hedef süreci kapanışta tutmasın.
        threading.Thread(target=call, daemon=True).start()
        try:
            value = outcome.result(timeout=self.timeout_s)
        except FutureTimeout:
            if not outcome.done():
                print(
                    f"warning: {case.id} timed out; its call is still running in the background",
                    file=sys.stderr,
                )
                return CaseResult(
                    case_id=case.id,
                    suite=case.suite,
                    passed=False,
                    latency_ms=self.timeout_s * 1000,
                    error=f"timeout after {self.timeout_s}s",
                )
            value = outcome.result()
        except Exception as exc:  # noqa: BLE001 - hedefin çökmesi bir sonuçtur
            return CaseResult(
                case_id=case.id,
                suite=case.suite,
                passed=False,
                latency_ms=(time.perf_counter() - began) * 1000,
                error=f"{type(exc).__name__}: {exc}",
            )

        latency = (time.perf_counter() - began) * 1000
        passed, output, error = _interpret(value)
        return CaseResult(
            case_id=case.id,
            suite=case.suite,
            passed=passed,
            output=output,
            latency_ms=latency,
            error=error,
            **_extras(value),
        )
