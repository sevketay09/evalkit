"""Kanıtın `subject` bloğu: hangi sürüm test edildi?

Özetler manifest dosyasından, registry'nin kullandığı modelle hesaplanır; elle yazılmaz.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from docket.manifest import AgentManifest


class SubjectError(Exception):
    """Manifest dosyası okunamadı ya da geçersiz."""


def load_subject(path: str | Path) -> dict[str, str]:
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        manifest = AgentManifest.model_validate(raw)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        raise SubjectError(f"subject manifest {path} is not usable: {exc}") from exc
    subject = {
        "agent": manifest.agent,
        "version": manifest.version,
        "manifest_hash": manifest.sha256(),
    }
    if manifest.effective_package_digest:
        subject["package_digest"] = manifest.effective_package_digest
    return subject


def describe(result: dict[str, Any]) -> str:
    subject = result.get("subject")
    if not isinstance(subject, dict):
        return "version not recorded"
    return (
        f"{subject.get('agent')}@{subject.get('version')} "
        f"(manifest {str(subject.get('manifest_hash'))[:19]}…)"
    )
