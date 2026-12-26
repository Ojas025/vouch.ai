"""Provide the test artifacts module."""

import base64
import hashlib
from pathlib import Path

import pytest

from vouch.artifacts import (
    MAX_ARTIFACT_SIZE_BYTES,
    AcquiredArtifact,
    ArtifactValidationError,
    validate_acquired_artifact,
)


@pytest.mark.parametrize(
    ("file_name", "mime_type", "content"),
    [
        ("notice.pdf", "application/pdf", b"%PDF-1.7\ncontent"),
        ("photo.png", "image/png", b"\x89PNG\r\n\x1a\npng-data"),
        ("photo.jpg", "image/jpeg", b"\xff\xd8\xff\xe0jpeg-data"),
        ("app.apk", "application/vnd.android.package-archive", b"PK\x03\x04apk-data"),
    ],
)
def test_valid_artifact_types_are_accepted(
    tmp_path: Path, file_name: str, mime_type: str, content: bytes
) -> None:
    """Run test valid artifact types are accepted."""
    path = tmp_path / file_name
    path.write_bytes(content)

    artifact = validate_acquired_artifact(
        AcquiredArtifact(path=path, file_name=file_name, mime_type=mime_type)
    )

    assert artifact.file_size_bytes == len(content)


def test_acquisition_rejects_missing_file(tmp_path: Path) -> None:
    """Run test acquisition rejects missing file."""
    missing = tmp_path / "missing.pdf"

    with pytest.raises(ArtifactValidationError, match="missing"):
        validate_acquired_artifact(
            AcquiredArtifact(path=missing, file_name="missing.pdf", mime_type="application/pdf")
        )


def test_acquisition_rejects_empty_file(tmp_path: Path) -> None:
    """Run test acquisition rejects empty file."""
    empty = tmp_path / "empty.pdf"
    empty.write_bytes(b"")

    with pytest.raises(ArtifactValidationError, match="size"):
        validate_acquired_artifact(
            AcquiredArtifact(path=empty, file_name="empty.pdf", mime_type="application/pdf")
        )


@pytest.mark.parametrize("bad_name", ["../notice.pdf", "dir\\notice.pdf", "notice\x00.pdf"])
def test_acquisition_rejects_unsafe_filenames(tmp_path: Path, bad_name: str) -> None:
    """Run test acquisition rejects unsafe filenames."""
    path = tmp_path / "safe.pdf"
    path.write_bytes(b"%PDF-1.7\ncontent")

    with pytest.raises(ArtifactValidationError, match="filename"):
        validate_acquired_artifact(
            AcquiredArtifact(path=path, file_name=bad_name, mime_type="application/pdf")
        )


@pytest.mark.parametrize(
    ("file_name", "mime_type", "content"),
    [
        ("photo.png", "image/png", b"not a png"),
        ("notice.pdf", "image/png", b"%PDF-1.7"),
        ("app.apk", "application/pdf", b"PK\x03\x04"),
    ],
)
def test_acquisition_rejects_mismatched_content(
    tmp_path: Path, file_name: str, mime_type: str, content: bytes
) -> None:
    """Run test acquisition rejects mismatched content."""
    path = tmp_path / file_name
    path.write_bytes(content)

    with pytest.raises(ArtifactValidationError):
        validate_acquired_artifact(
            AcquiredArtifact(path=path, file_name=file_name, mime_type=mime_type)
        )


def test_acquisition_rejects_files_over_limit(tmp_path: Path) -> None:
    """Run test acquisition rejects files over limit."""
    path = tmp_path / "large.pdf"
    path.write_bytes(b"%PDF-1.7" + b"x" * MAX_ARTIFACT_SIZE_BYTES)

    with pytest.raises(ArtifactValidationError, match="size"):
        validate_acquired_artifact(
            AcquiredArtifact(path=path, file_name="large.pdf", mime_type="application/pdf")
        )


def test_acquisition_accepts_matching_hex_provider_digest(tmp_path: Path) -> None:
    """Run test acquisition accepts matching hex provider digest."""
    content = b"%PDF-1.7\ncontent"
    path = tmp_path / "notice.pdf"
    path.write_bytes(content)
    digest_hex = hashlib.sha256(content).hexdigest().upper()

    artifact = validate_acquired_artifact(
        AcquiredArtifact(
            path=path,
            file_name="notice.pdf",
            mime_type="application/pdf",
            provider_sha256=digest_hex,
        )
    )

    assert artifact.file_size_bytes == len(content)


def test_acquisition_accepts_matching_base64_provider_digest(tmp_path: Path) -> None:
    """Run test acquisition accepts matching base64 provider digest."""
    content = b"%PDF-1.7\ncontent"
    path = tmp_path / "notice.pdf"
    path.write_bytes(content)
    digest_b64 = base64.b64encode(hashlib.sha256(content).digest()).decode("ascii")

    artifact = validate_acquired_artifact(
        AcquiredArtifact(
            path=path,
            file_name="notice.pdf",
            mime_type="application/pdf",
            provider_sha256=digest_b64,
        )
    )

    assert artifact.file_size_bytes == len(content)


def test_acquisition_rejects_source_digest_mismatch(tmp_path: Path) -> None:
    """Run test acquisition rejects source digest mismatch."""
    path = tmp_path / "notice.pdf"
    path.write_bytes(b"%PDF-1.7\ncontent")

    with pytest.raises(ArtifactValidationError, match="digest"):
        validate_acquired_artifact(
            AcquiredArtifact(
                path=path,
                file_name="notice.pdf",
                mime_type="application/pdf",
                provider_sha256="0" * 64,
            )
        )
