"""Secret scanning: text in, findings out. A finding names the rule and the line, never the value.

Kingfisher runs in process with its bundled rules, plus a space's own rules. knowr
never calls Kingfisher's validators, so no text leaves the container.
"""

import hashlib
import os
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml
from kingfisher_sdk import DetectionPolicy, Rules, Scanner

KNOWR_TOKEN_RULE = "knowr.token"
KNOWR_TOKEN = re.compile(r"(?<![A-Za-z0-9_])knowrs?_[a-z2-7]{52}(?![A-Za-z0-9_])")
SCAN_TIMEOUT = 10.0


@dataclass(frozen=True, order=True)
class SecretFinding:
    line: int
    rule: str


class ScanError(Exception):
    """The scan couldn't finish, so the text can't be trusted to be free of secrets."""


class RulesError(Exception):
    """A space's rules that Kingfisher can't compile."""


class SecretScanner:
    def __init__(self, rules: Rules, allow: Sequence[str]):
        self.rules = rules
        self._allow = [re.compile(pattern) for pattern in allow]
        policy = DetectionPolicy(inline_ignores=False)
        self._scanner = Scanner(rules, policy=policy, redact=not self._allow)
        self._lock = threading.Lock()

    def scan(self, text: str) -> list[SecretFinding]:
        """Returns the secrets found in text, by line, after dropping allowed values."""
        try:
            with self._lock:
                found = self._scanner.scan(text.encode("utf-8"), timeout=SCAN_TIMEOUT)
        except (TimeoutError, RuntimeError):
            raise ScanError("the secret scan didn't finish") from None
        findings = {
            SecretFinding(finding.location["line"], finding.rule_id)
            for finding in found
            if finding.visible and not self._allowed(finding.secret)
        }
        for match in KNOWR_TOKEN.finditer(text):
            if not self._allowed(match.group()):
                findings.add(SecretFinding(text.count("\n", 0, match.start()) + 1, KNOWR_TOKEN_RULE))
        return sorted(findings)

    def _allowed(self, value: str) -> bool:
        return any(pattern.fullmatch(value) for pattern in self._allow)


_scanners: dict[tuple[str, tuple[str, ...]], SecretScanner] = {}
_scanners_lock = threading.Lock()


def scanner(cache_dir: Path, rules: Sequence[dict] = (), allow: Sequence[str] = ()) -> SecretScanner:
    """Returns a scanner for a space's rules and allow list, compiling them once per process.

    Kingfisher caches compiled rules under cache_dir, so later processes start quickly.
    """
    text = yaml.safe_dump({"rules": list(rules)}, sort_keys=True) if rules else ""
    key = (hashlib.sha256(text.encode()).hexdigest(), tuple(allow))
    with _scanners_lock:
        if key not in _scanners:
            paths = [_rules_file(cache_dir, text, key[0])] if rules else []
            catalog_dir = _private_dir(cache_dir / "kingfisher")
            try:
                compiled = Rules(paths, cache_dir=catalog_dir)
            except (RuntimeError, ValueError) as error:
                raise RulesError(f"Kingfisher can't compile the rules: {str(error)[:300]}") from None
            _scanners[key] = SecretScanner(compiled, allow)
        return _scanners[key]


def _rules_file(cache_dir: Path, text: str, checksum: str) -> Path:
    """Writes a space's rules where Kingfisher can read them, named by their content."""
    path = _private_dir(cache_dir / "rules") / f"{checksum[:16]}.yaml"
    if not path.exists():
        partial = path.with_suffix(f".{os.getpid()}.partial")
        partial.write_text(text)
        partial.replace(path)
    return path


def _private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path
