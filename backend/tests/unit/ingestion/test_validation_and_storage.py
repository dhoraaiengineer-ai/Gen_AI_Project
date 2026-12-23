"""Upload validation (type from bytes, names, size), scanning and object paths (ADR-046)."""

from __future__ import annotations

import io
import zipfile

import pytest

from src.core.errors import ValidationFailed
from src.ingestion.scanning import EICAR, ScanVerdict, SignatureScanner, scan_allows
from src.ingestion.validation import sanitise_name, validate_upload
from src.providers.storage import check_path

MB = 1024 * 1024
T, D = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01", "11111111-2222-3333-4444-555555555555"


def _ooxml(part: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr(f"{part}document.xml", "<x/>")
    return buf.getvalue()


@pytest.mark.parametrize(
    ("name", "data", "mime"),
    [
        ("report.pdf", b"%PDF-1.7 ...", "application/pdf"),
        ("chart.png", b"\x89PNG\r\n\x1a\n....", "image/png"),
        ("photo.jpeg", b"\xff\xd8\xff\xe0....", "image/jpeg"),
        ("notes.md", "Risk — limits".encode(), "text/markdown"),
        (
            "memo.docx",
            _ooxml("word/"),
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
    ],
)
def test_accepted_types_by_content(name: str, data: bytes, mime: str) -> None:
    assert validate_upload(name, data, 20 * MB).mime_type == mime


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("report.pdf", b"not a pdf"),
        ("memo.docx", b"PK\x03\x04 broken zip"),
        ("memo.docx", _ooxml("xl/")),  # a spreadsheet package renamed to .docx
        ("legacy.doc", b"\xd0\xcf\x11\xe0"),
        ("tool.exe", b"MZ\x90\x00"),
        ("archive.zip", _ooxml("word/")),
        ("notes.txt", b"bin\x00ary"),
        ("notes.txt", b"\xff\xfe latin junk"),
        ("noextension", b"data"),
    ],
)
def test_rejected_content(name: str, data: bytes) -> None:
    with pytest.raises(ValidationFailed):
        validate_upload(name, data, 20 * MB)


def test_size_and_empty_limits() -> None:
    with pytest.raises(ValidationFailed, match="larger"):
        validate_upload("a.txt", b"a" * (MB + 1), MB)
    with pytest.raises(ValidationFailed, match="empty"):
        validate_upload("a.txt", b"", MB)


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\Users\\x\\Q2 report.pdf", "Q2 report.pdf"),
        ("evil<script>.md", "evil_script_.md"),
    ],
)
def test_names_are_sanitised_to_a_base_name(raw: str, clean: str) -> None:
    assert sanitise_name(raw) == clean


async def test_scanner_flags_eicar_and_never_claims_clean() -> None:
    scanner = SignatureScanner()
    assert (await scanner.scan(b"prefix" + EICAR)).status == "infected"
    assert (await scanner.scan(b"ordinary text")).status == "not_scanned"


def test_unscanned_allowed_only_when_configured() -> None:
    unscanned = ScanVerdict("not_scanned")
    assert scan_allows(unscanned, allow_unscanned=True)
    assert not scan_allows(unscanned, allow_unscanned=False)
    assert not scan_allows(ScanVerdict("infected"), allow_unscanned=True)
    assert scan_allows(ScanVerdict("clean"), allow_unscanned=False)


@pytest.mark.parametrize(
    "path",
    [
        f"tenant/{T}/documents/{D}/1/source",
        f"tenant/{T}/documents/{D}/12/source",
    ],
)
def test_backend_built_paths_are_accepted(path: str) -> None:
    assert check_path(path) == path


@pytest.mark.parametrize(
    "path",
    [
        f"tenant/{T}/documents/{D}/1/../../other",
        f"tenant/{T}/documents/{D}/0/source",
        f"tenant/{T}/documents/report.pdf/1/source",
        "tenant/../secrets",
        f"/tenant/{T}/documents/{D}/1/source",
    ],
)
def test_other_paths_are_refused(path: str) -> None:
    with pytest.raises(ValueError):
        check_path(path)
