"""Registry'nin kabul ettiği kanıt biçimi.

Buradaki tek kural var: payload'ı **registry'nin kendi doğrulayıcısı** kontrol
eder. evalkit kendi şemasını uydurmaz; `docket.eval_result` neyi kanıt
sayıyorsa onu üretir, imzayı da `eval_attestation` ile atar. Böylece iki uçta
tek bir doğruluk kaynağı kalır.
"""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from typing import Any
from urllib.parse import quote

from docket.eval_attestation import build_attestation
from docket.eval_result import parse_eval_result
from docket.signers import Signer

from .harness import RunRecord


class ResultError(Exception):
    """Üretilen sonuç registry'nin kanıt kurallarını karşılamıyor."""


def build_result(
    record: RunRecord,
    *,
    threshold: float = 0.9,
    signer: Signer | None = None,
    extras: dict[str, Any] | None = None,
) -> dict:
    if record.total == 0:
        raise ResultError("cannot build an eval result from zero cases")

    suites: dict[str, dict[str, Any]] = {}
    for name in sorted({case.suite for case in record.cases}):
        cases = [case for case in record.cases if case.suite == name]
        passed = sum(1 for case in cases if case.passed)
        rate = passed / len(cases)
        suites[name] = {
            "passed": rate >= threshold,
            "success_rate": round(rate, 6),
            "total_cases": len(cases),
        }

    payload: dict[str, Any] = {
        "suite": record.suite,
        "success_rate": round(record.success_rate, 6),
        "total_cases": record.total,
        "dataset_hash": record.dataset_hash,
        "harness_version": record.harness_version,
        "started_at": record.started_at.isoformat(),
        "finished_at": record.finished_at.isoformat(),
        "suites": suites,
    }
    if record.repeat > 1:
        # `total_cases` vaka sayısı olarak kalır; deneme sayısı ayrı alandır.
        payload["repeat"] = record.repeat
        payload["total_attempts"] = record.total_attempts
        if record.repeat_tag:
            payload["repeat_tag"] = record.repeat_tag
    if extras:
        # Registry ek alanlara izin veriyor; etiketsiz vaka sayısı görünür kalsın.
        # Extras MUST be added before the attestation: the signature covers every
        # field except `attestation`, so adding a field afterwards invalidates it.
        payload.update({key: value for key, value in extras.items() if key not in payload})
    if signer is not None:
        payload["attestation"] = build_attestation(payload, signer)

    try:
        parse_eval_result(payload)
    except Exception as exc:  # noqa: BLE001 - registry'nin reddi tek tipe indirgenir
        raise ResultError(f"registry would reject this result: {exc}") from exc
    return payload


def write_cases(record: RunRecord, path: str | Path) -> tuple[Path, str]:
    """Vaka bazlı kanıt ayrı dosyaya: registry'ye gitmez, regresyon için gerekir."""
    file = Path(path)
    lines = [json.dumps(case.to_json(), sort_keys=True) for case in record.cases]
    body = "\n".join(lines) + "\n"
    file.write_text(body, encoding="utf-8")
    return file, "sha256:" + sha256(body.encode("utf-8")).hexdigest()


def load_rows(path: str | Path) -> dict[str, dict[str, Any]]:
    """case_id → its whole evidence row, for the report."""
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    return {row["case_id"]: row for row in map(json.loads, filter(str.strip, lines))}


def evidence_note(row: dict[str, Any], trace_url: str | None = None) -> str:
    """ "trace … · failed checks: …" of one case; empty when the target reported neither."""
    notes = []
    if trace_id := row.get("trace_id"):
        link = trace_url.replace("{trace_id}", quote(trace_id, safe="")) if trace_url else trace_id
        notes.append(f"trace {link}")
    if checks := row.get("failed_checks"):
        notes.append("failed checks: " + "; ".join(checks))
    return " · ".join(notes)


def usage_line(baseline: dict[str, dict], current: dict[str, dict]) -> str:
    """Cost and duration against the baseline. For the reader only: it never blocks."""

    def total(rows: dict[str, dict], key: str) -> float | None:
        values = [row[key] for row in rows.values() if row.get(key) is not None]
        return sum(values) if values else None

    parts = []
    for label, key, scale, digits, unit in (
        ("cost", "cost_usd", 1.0, 4, " USD"),
        ("duration", "latency_ms", 0.001, 1, "s"),
    ):
        now, before = total(current, key), total(baseline, key)
        if now is None:
            continue
        delta = "" if before is None else f" ({(now - before) * scale:+.{digits}f})"
        parts.append(f"{label} {now * scale:.{digits}f}{unit}{delta}")
    return "  · " + ", ".join(parts) if parts else ""


def load_cases(path: str | Path) -> dict[str, bool]:
    """case_id → passed. Regresyon karşılaştırması bunun üstünde çalışır."""
    results: dict[str, bool] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        results[row["case_id"]] = bool(row["passed"])
    return results


def flaky_lines(path: str | Path) -> list[str]:
    """Denemelerinin bir kısmını geçemeyen vakalar, vaka kanıt dosyasından."""
    lines = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        row = json.loads(line) if line.strip() else {}
        if row.get("passed_attempts", 0) < row.get("attempts", 0):
            lines.append(
                f"  ✗ {row['case_id']}: {row['passed_attempts']} of {row['attempts']} "
                "attempts passed"
            )
    return lines
