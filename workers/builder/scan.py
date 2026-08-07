"""Vulnerability gate between building an image and publishing it.

Blocking findings stop the release. The default threshold is CRITICAL with unfixed issues
ignored, because a base image always carries some open advisories nobody can act on, and a
gate that blocks everything gets switched off within a week.

The scanner is required. If trivy is missing the worker refuses to start, rather than
quietly releasing unscanned images.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass

SCAN_TIMEOUT_SECONDS = 600


class ScannerUnavailable(RuntimeError):
    """No scanner on this host. The build worker must not run without one."""


@dataclass(frozen=True)
class ScanResult:
    blocked: bool
    findings: tuple[str, ...]

    def summary(self) -> str:
        if not self.blocked:
            return "no blocking vulnerabilities"
        listed = ", ".join(self.findings[:10])
        extra = f" and {len(self.findings) - 10} more" if len(self.findings) > 10 else ""
        return f"{len(self.findings)} blocking findings: {listed}{extra}"


def severities() -> str:
    return os.environ.get("PAAS_SCAN_SEVERITY", "CRITICAL")


def require_scanner() -> str:
    path = shutil.which("trivy")
    if path is None:
        raise ScannerUnavailable(
            "trivy is not installed; the build worker will not publish unscanned images"
        )
    return path


def scan(image: str) -> ScanResult:
    require_scanner()
    result = subprocess.run(
        [
            "trivy", "image",
            "--quiet",
            "--format", "json",
            "--severity", severities(),
            "--ignore-unfixed",
            "--scanners", "vuln,secret",
            image,
        ],
        capture_output=True,
        text=True,
        timeout=SCAN_TIMEOUT_SECONDS,
    )
    if result.returncode != 0 and not result.stdout.strip():
        raise ScannerUnavailable(f"trivy failed: {(result.stderr or '').strip()[:300]}")

    return parse_report(json.loads(result.stdout or "{}"))


def parse_report(report: dict) -> ScanResult:
    """Turn a trivy JSON report into a release decision."""
    findings: list[str] = []
    for target in report.get("Results") or []:
        for vuln in target.get("Vulnerabilities") or []:
            findings.append(f"{vuln.get('VulnerabilityID')} in {vuln.get('PkgName')}")
        for secret in target.get("Secrets") or []:
            # A committed credential blocks the release regardless of severity.
            findings.append(f"secret {secret.get('RuleID')} in {target.get('Target')}")

    return ScanResult(blocked=bool(findings), findings=tuple(findings))
