"""CLI: hash · run · check.

CI'da iki komut yeter: `run` sonucu üretir, `check` baseline'a göre kapıyı açar
ya da kapatır. İkisi de aynı `compare` fonksiyonunu kullanır.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from docket.signers import Ed25519Signer, HmacSigner, Signer, SignerError

from .dataset import load_dataset
from .harness import Harness, HarnessError
from .regression import compare, summary
from .result import (
    build_result,
    evidence_note,
    flaky_lines,
    load_cases,
    load_rows,
    usage_line,
    write_cases,
)
from .subject import SubjectError, describe, load_subject


def _load_target(spec: str) -> Any:
    module_name, _, attribute = spec.partition(":")
    if not module_name or not attribute:
        raise SystemExit("--target must look like 'module:function'")
    module = importlib.import_module(module_name)
    target = module
    for part in attribute.split("."):
        target = getattr(target, part)
    return target


def _trace_url(template: str) -> str:
    if "{trace_id}" not in template:
        raise argparse.ArgumentTypeError("the trace URL needs a {trace_id} placeholder")
    return template


def _signer(args: argparse.Namespace) -> Signer | None:
    """HMAC is the default; Ed25519 needs both the private key file and its key id."""
    if args.sign_ed25519_key or args.sign_kid:
        if args.sign_key_env:
            raise SystemExit("use either --sign-key-env or --sign-ed25519-key, not both")
        if not (args.sign_ed25519_key and args.sign_kid):
            raise SystemExit("--sign-ed25519-key and --sign-kid go together")
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", args.sign_kid):
            raise SystemExit("--sign-kid may hold letters, digits, '.', '_' and '-' only")
        return Ed25519Signer(private_key_path=args.sign_ed25519_key, kid=args.sign_kid)
    if not args.sign_key_env:
        return None
    key = os.environ.get(args.sign_key_env)
    if not key:
        raise SystemExit(f"environment variable {args.sign_key_env} is not set")
    return HmacSigner(key)


def _report_lines(
    report: Any, baseline_path: Path, current_path: Path, trace_url: str | None
) -> list[str]:
    """Trace and checks of each newly broken case, then cost and duration."""
    if not current_path.exists():
        return []
    rows = load_rows(current_path)
    lines = []
    for case_id in report.new_failures:
        if note := evidence_note(rows.get(case_id, {}), trace_url):
            lines.append(f"  ✗ {case_id}: {note}")
    if baseline_path.exists() and (usage := usage_line(load_rows(baseline_path), rows)):
        lines.append(usage)
    return lines


def cmd_hash(args: argparse.Namespace) -> int:
    dataset = load_dataset(args.dataset, name=args.name)
    print(f"{dataset.hash}  {len(dataset)} cases  {dataset.name}")
    for name, cases in dataset.suites().items():
        print(f"  · {name}: {len(cases)} cases")
    return 0


def cmd_import_traces(args: argparse.Namespace) -> int:
    from .traces import cases_from_journal, load_journal, load_labels, write_cases

    entries = load_journal(args.journal)
    labels = load_labels(args.labels)
    imported = cases_from_journal(
        entries,
        labels=labels,
        suite=args.suite,
        include_failed=args.include_failed,
        agent=args.agent,
    )
    if not imported.cases:
        print("[FAIL] no case could be imported from this journal", file=sys.stderr)
        return 1

    out = Path(args.out)
    write_cases(imported.cases, out)
    labelled = len(imported.cases) - len(imported.unlabeled)
    print(
        f"imported {len(imported.cases)} case(s) from {imported.runs} run(s) "
        f"· {labelled} labelled · {len(imported.unlabeled)} unlabelled "
        f"· {imported.skipped_failed} failed run(s) skipped"
    )
    if imported.skipped_no_task:
        print(f"  · {imported.skipped_no_task} run(s) had no task and were skipped")
    if imported.unlabeled:
        print(
            f"  ! {len(imported.unlabeled)} case(s) have no expected value: they can be run, "
            f"but they cannot pass until a human labels them ({args.labels or 'no labels file'})"
        )
    print(f"  · dataset {imported.dataset_hash[:19]}… → {out}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    dataset = load_dataset(args.dataset, name=args.name)
    unlabeled = sum(1 for case in dataset.cases if case.expected is None)
    target = _load_target(args.target)
    subject = load_subject(args.subject_manifest) if args.subject_manifest else None
    package_digest = args.package_digest
    if subject and "package_digest" in subject:
        if package_digest not in (None, subject["package_digest"]):
            raise SubjectError("--package-digest differs from the subject manifest")
        package_digest = subject["package_digest"]

    signer = _signer(args)

    harness = Harness(args.harness_version, timeout_s=args.timeout)
    record = harness.run(
        dataset,
        target,
        suite=args.suite or dataset.name,
        workers=args.workers,
        repeat=args.repeat,
        repeat_tag=args.repeat_tag,
    )
    extras: dict[str, Any] = {"unlabeled_cases": unlabeled}
    if package_digest:
        extras["package_digest"] = package_digest
    if subject:
        extras["subject"] = subject
    try:
        payload = build_result(record, threshold=args.threshold, signer=signer, extras=extras)
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1

    out = Path(args.out)
    out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"{payload['suite']}: {record.passed}/{record.total} cases "
        f"({payload['success_rate']:.4f}) · dataset {payload['dataset_hash'][:19]}… "
        f"· harness {payload['harness_version']}"
    )

    cases_path = Path(args.cases_out) if args.cases_out else out.with_suffix(".cases.jsonl")
    _, cases_hash = write_cases(record, cases_path)
    print(f"  · per-case evidence: {cases_path} ({cases_hash[:19]}…)")

    if unlabeled:
        print(f"  ! {unlabeled} case(s) are unlabelled: their failures may be missing expectations")
    for line in flaky_lines(cases_path):
        print(line)
    failures = [case for case in record.cases if not case.passed and case.passed_attempts == 0]
    for case in failures[:10]:
        print(f"  ✗ {case.case_id}: {case.error or case.output}")
        if note := evidence_note(case.to_json(), args.trace_url):
            print(f"    {note}")
    if len(failures) > 10:
        print(f"  … {len(failures) - 10} more failures in {cases_path}")

    if args.baseline:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        baseline_cases = (
            load_cases(args.baseline_cases)
            if args.baseline_cases
            else load_cases(Path(args.baseline).with_suffix(".cases.jsonl"))
            if Path(args.baseline).with_suffix(".cases.jsonl").exists()
            else None
        )
        report = compare(
            baseline,
            payload,
            max_drop=args.max_drop,
            baseline_cases=baseline_cases,
            current_cases=load_cases(cases_path) if baseline_cases is not None else None,
            allow_dataset_change=args.allow_dataset_change,
        )
        print(summary(report))
        old_path = Path(args.baseline_cases or Path(args.baseline).with_suffix(".cases.jsonl"))
        for line in _report_lines(report, old_path, cases_path, args.trace_url):
            print(line)
        if not report.passed:
            return 1
    if args.fail_on_unlabeled and unlabeled:
        print(f"[FAIL] {unlabeled} unlabelled case(s); strict mode refuses them", file=sys.stderr)
        return 1
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    current = json.loads(Path(args.result).read_text(encoding="utf-8"))
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    baseline_cases = (
        load_cases(args.baseline_cases)
        if args.baseline_cases
        else load_cases(Path(args.baseline).with_suffix(".cases.jsonl"))
        if Path(args.baseline).with_suffix(".cases.jsonl").exists()
        else None
    )
    current_cases = (
        load_cases(args.result_cases)
        if args.result_cases
        else load_cases(Path(args.result).with_suffix(".cases.jsonl"))
        if Path(args.result).with_suffix(".cases.jsonl").exists()
        else None
    )
    report = compare(
        baseline,
        current,
        max_drop=args.max_drop,
        baseline_cases=baseline_cases,
        current_cases=current_cases,
        allow_dataset_change=args.allow_dataset_change,
    )
    print(summary(report))
    old_path = Path(args.baseline_cases or Path(args.baseline).with_suffix(".cases.jsonl"))
    new_path = Path(args.result_cases or Path(args.result).with_suffix(".cases.jsonl"))
    for line in _report_lines(report, old_path, new_path, args.trace_url):
        print(line)
    if "subject" in baseline or "subject" in current:
        print(f"  · baseline: {describe(baseline)}")
        print(f"  · current: {describe(current)}")
    result_cases = Path(args.result_cases or Path(args.result).with_suffix(".cases.jsonl"))
    if result_cases.exists():
        for line in flaky_lines(result_cases):
            print(line)
    return 0 if report.passed else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="docket-evalkit", description="Produce eval evidence a registry can verify."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    hash_cmd = sub.add_parser("hash", help="print the canonical dataset hash")
    hash_cmd.add_argument("--dataset", required=True)
    hash_cmd.add_argument("--name")
    hash_cmd.set_defaults(func=cmd_hash)

    run = sub.add_parser("run", help="run the dataset and write a registry-ready result")
    run.add_argument("--dataset", required=True)
    run.add_argument("--target", required=True, help="module:function")
    run.add_argument("--suite", help="suite name reported to the registry")
    run.add_argument("--name", help="dataset name (defaults to the file stem)")
    run.add_argument("--harness-version", required=True)
    run.add_argument("--threshold", type=float, default=0.9)
    run.add_argument("--timeout", type=float, default=30.0)
    run.add_argument("--workers", type=int, default=1, help="cases run in parallel")
    run.add_argument(
        "--repeat", type=int, default=1, help="attempts per case; all of them must pass"
    )
    run.add_argument("--repeat-tag", help="repeat only the cases carrying this tag")
    run.add_argument(
        "--subject-manifest",
        help="agent manifest of the version under test; fills the signed `subject` block",
    )
    run.add_argument("--out", required=True)
    run.add_argument("--cases-out")
    run.add_argument("--sign-key-env", help="env var holding the HMAC key for the attestation")
    run.add_argument("--sign-ed25519-key", help="Ed25519 private key file (PEM), with --sign-kid")
    run.add_argument("--sign-kid", help="key id written into the Ed25519 signature")
    run.add_argument("--trace-url", type=_trace_url, help="link template with {trace_id}")
    run.add_argument(
        "--package-digest",
        help="content digest of the evaluated agent package (bound into signed evidence)",
    )
    run.add_argument("--baseline")
    run.add_argument("--baseline-cases")
    run.add_argument("--max-drop", type=float, default=0.02)
    run.add_argument("--allow-dataset-change", action="store_true")
    run.add_argument(
        "--fail-on-unlabeled",
        action="store_true",
        help="exit 1 when the dataset still has cases without an expected value",
    )
    run.set_defaults(func=cmd_run)

    traces = sub.add_parser(
        "import-traces", help="draft dataset cases from an agent-runner journal"
    )
    traces.add_argument("--journal", required=True)
    traces.add_argument("--out", required=True)
    traces.add_argument("--labels", help="JSON object {run_id: expected}")
    traces.add_argument("--suite", default="from-traces")
    traces.add_argument("--agent", help="only import runs of this agent")
    traces.add_argument(
        "--include-failed", action="store_true", help="also draft cases from failed runs"
    )
    traces.set_defaults(func=cmd_import_traces)

    check = sub.add_parser("check", help="compare a result with a baseline")
    check.add_argument("--result", required=True)
    check.add_argument("--baseline", required=True)
    check.add_argument("--result-cases")
    check.add_argument("--baseline-cases")
    check.add_argument("--max-drop", type=float, default=0.02)
    check.add_argument("--allow-dataset-change", action="store_true")
    check.add_argument("--trace-url", type=_trace_url, help="link template with {trace_id}")
    check.set_defaults(func=cmd_check)
    return parser


def main(argv: list[str] | None = None) -> int:
    from .dataset import DatasetError

    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except (DatasetError, SubjectError, SignerError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except HarnessError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
