"""Test hedefleri: CLI ve harness'ın çağırdığı saf fonksiyonlar."""

from __future__ import annotations

import time
from typing import Any


def always_pass(case: Any) -> bool:
    return True


def never_pass(case: Any) -> bool:
    return False


def routing_ok(case: Any) -> tuple[bool, str]:
    """`input.answer` beklenen metni içeriyorsa geçer."""
    answer = case.input.get("answer", "")
    return case.expected in answer, answer


def fails_on_second(case: Any) -> bool:
    return case.id not in {"case-2", "case-5"}


def crashes(case: Any) -> bool:
    raise RuntimeError(f"boom on {case.id}")


def slow(case: Any) -> bool:
    time.sleep(0.3)
    return True


_attempts: dict[str, int] = {}


def flaky(case: Any) -> bool:
    """`case-2` fails on its second attempt of every three."""
    _attempts[case.id] = _attempts.get(case.id, 0) + 1
    return case.id != "case-2" or _attempts[case.id] % 3 != 2
