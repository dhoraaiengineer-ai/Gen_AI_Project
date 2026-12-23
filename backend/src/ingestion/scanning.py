"""Malware scanning port and the built-in placeholder (ADR-046).

No antivirus engine runs locally. :class:`SignatureScanner` recognises the standard EICAR test
file (so the rejection path is real and testable) and otherwise reports ``not_scanned`` — it
never claims a file is ``clean``. Unscanned files are accepted only where
``ALLOW_UNSCANNED_DOCUMENTS`` is true; settings refuse that in staging and production, so a real
scanner (e.g. ClamAV or Microsoft Defender for Storage) must be plugged in before release.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

EICAR = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


@dataclass(frozen=True)
class ScanVerdict:
    status: str  # not_scanned | clean | infected | error
    detail: str | None = None


class MalwareScanner(Protocol):
    async def scan(self, data: bytes) -> ScanVerdict: ...


class SignatureScanner:
    async def scan(self, data: bytes) -> ScanVerdict:
        if EICAR in data:
            return ScanVerdict("infected", "EICAR test signature")
        return ScanVerdict("not_scanned")


def scan_allows(verdict: ScanVerdict, *, allow_unscanned: bool) -> bool:
    return verdict.status == "clean" or (verdict.status == "not_scanned" and allow_unscanned)
