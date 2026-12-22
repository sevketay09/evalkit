"""Regresyon kapısı: yeni sonuç baseline'a göre daha mı kötü?

Üç ayrı soru sorulur, çünkü ortalama tek başına yalan söyler:

1. **Dataset aynı mı?** Farklı dataset'lerin oranlarını karşılaştırmak anlamsız.
2. **Oran düştü mü?** `success_rate` farkı eşiği aşarsa düşer.
3. **Tek tek hangi vakalar bozuldu?** Ortalama aynı kalırken bir vaka iyileşip
   iki vaka bozulabilir; "geçen vaka şimdi kalıyor" her zaman regresyondur.

Kapsam daralması da regresyondur: baseline'daki bir vaka yeni koşuda hiç
çalışmamışsa, oran yükselmiş görünse bile kanıt zayıflamıştır.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class RegressionReport:
    passed: bool = True
    reasons: list[str] = field(default_factory=list)
    success_rate_delta: float = 0.0
    new_failures: list[str] = field(default_factory=list)
    fixed: list[str] = field(default_factory=list)
    missing_cases: list[str] = field(default_factory=list)

    def fail(self, reason: str) -> None:
        self.passed = False
        self.reasons.append(reason)


def compare(
    baseline: dict[str, Any],
    current: dict[str, Any],
    *,
    max_drop: float = 0.02,
    baseline_cases: dict[str, bool] | None = None,
    current_cases: dict[str, bool] | None = None,
    allow_dataset_change: bool = False,
) -> RegressionReport:
    report = RegressionReport()

    if baseline.get("dataset_hash") != current.get("dataset_hash") and not allow_dataset_change:
        report.fail(
            f"dataset changed: baseline {baseline.get('dataset_hash')} "
            f"vs current {current.get('dataset_hash')}"
        )

    if baseline.get("harness_version") != current.get("harness_version"):
        report.fail(
            f"harness version changed: {baseline.get('harness_version')} → "
            f"{current.get('harness_version')}; results are not comparable"
        )

    settings = [(r.get("repeat", 1), r.get("repeat_tag")) for r in (baseline, current)]
    if settings[0] != settings[1]:
        report.fail(
            f"repeat settings changed (repeat, tag): {settings[0]} → {settings[1]}; "
            "results are not comparable"
        )

    baseline_rate = float(baseline.get("success_rate") or 0.0)
    current_rate = float(current.get("success_rate") or 0.0)
    report.success_rate_delta = round(current_rate - baseline_rate, 6)
    if current_rate < baseline_rate - max_drop:
        report.fail(
            f"success_rate dropped by {abs(report.success_rate_delta):.4f} "
            f"(baseline {baseline_rate:.4f} → current {current_rate:.4f}, limit {max_drop:.4f})"
        )

    if baseline_cases is not None and current_cases is not None:
        report.new_failures = sorted(
            case
            for case, passed in baseline_cases.items()
            if passed and not current_cases.get(case, False)
        )
        report.fixed = sorted(
            case
            for case, passed in current_cases.items()
            if passed and not baseline_cases.get(case, False)
        )
        report.missing_cases = sorted(set(baseline_cases) - set(current_cases))
        if report.new_failures:
            report.fail(f"cases that used to pass now fail: {report.new_failures}")
        if report.missing_cases:
            report.fail(f"cases from the baseline were not executed: {report.missing_cases}")

    return report


def summary(report: RegressionReport) -> str:
    status = "PASS" if report.passed else "FAIL"
    lines = [
        f"[{status}] regression gate",
        f"  · success_rate delta {report.success_rate_delta:+.4f}",
        f"  · new failures {len(report.new_failures)} · fixed {len(report.fixed)} "
        f"· missing {len(report.missing_cases)}",
    ]
    for reason in report.reasons:
        lines.append(f"  ! {reason}")
    return "\n".join(lines)
