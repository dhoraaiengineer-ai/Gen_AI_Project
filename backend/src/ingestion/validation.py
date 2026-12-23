"""Upload validation: file name, type allow-list checked against the actual bytes, size (ADR-046).

The extension is only a claim. Binary formats must carry their real signature (PDF, PNG, JPEG,
Office Open XML packages with the expected part), text formats must be valid UTF-8 without NUL
bytes. Anything else — legacy Office, executables, archives, mismatches — is rejected before it
is stored or parsed.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass

from src.core.errors import ValidationFailed

_OOXML = {
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "word/"),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xl/"),
    "pptx": ("application/vnd.openxmlformats-officedocument.presentationml.presentation", "ppt/"),
}
_BINARY = {
    "pdf": ("application/pdf", (b"%PDF-",)),
    "png": ("image/png", (b"\x89PNG\r\n\x1a\n",)),
    "jpg": ("image/jpeg", (b"\xff\xd8\xff",)),
    "jpeg": ("image/jpeg", (b"\xff\xd8\xff",)),
}
_TEXT = {
    "txt": "text/plain",
    "md": "text/markdown",
    "csv": "text/csv",
    "tsv": "text/csv",
    "json": "application/json",
    "html": "text/html",
    "htm": "text/html",
    "xml": "text/plain",
    "sql": "text/plain",
    "eml": "message/rfc822",
}
_NAME = re.compile(r"[^A-Za-z0-9._ -]+")


@dataclass(frozen=True)
class ValidatedFile:
    name: str  # sanitised file name (used as the document's source)
    extension: str
    mime_type: str
    size: int


def sanitise_name(raw: str) -> str:
    """Base name only, safe characters, bounded length; never a path."""
    base = raw.replace("\\", "/").rsplit("/", 1)[-1].strip()
    clean = _NAME.sub("_", base).strip(" .")[:200]
    if not clean or "." not in clean:
        raise ValidationFailed("the file needs a name with an extension")
    return clean


def validate_upload(raw_name: str, data: bytes, max_bytes: int) -> ValidatedFile:
    if not data:
        raise ValidationFailed("empty file")
    if len(data) > max_bytes:
        raise ValidationFailed(f"file is larger than {max_bytes // (1024 * 1024)} MB")
    name = sanitise_name(raw_name)
    ext = name.rsplit(".", 1)[-1].lower()
    if ext in _OOXML:
        mime, part = _OOXML[ext]
        if not _is_ooxml(data, part):
            raise ValidationFailed(f"the file content is not a valid .{ext} document")
    elif ext in _BINARY:
        mime, signatures = _BINARY[ext]
        if not data.startswith(signatures):
            raise ValidationFailed(f"the file content does not match .{ext}")
    elif ext in _TEXT:
        mime = _TEXT[ext]
        if b"\x00" in data:
            raise ValidationFailed("text files must not contain binary data")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidationFailed("text files must be UTF-8") from exc
    else:
        raise ValidationFailed(f".{ext} files are not accepted")
    return ValidatedFile(name, ext, mime, len(data))


def _is_ooxml(data: bytes, part: str) -> bool:
    if not data.startswith(b"PK\x03\x04"):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
    except zipfile.BadZipFile:
        return False
    return "[Content_Types].xml" in names and any(n.startswith(part) for n in names)
