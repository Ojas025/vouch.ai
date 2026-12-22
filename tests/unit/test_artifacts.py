from pathlib import Path

import pytest

from vouch.artifacts import AcquiredArtifact, ArtifactValidationError, validate_acquired_artifact


def test_valid_pdf_acquisition_is_accepted(tmp_path: Path) -> None:
    path = tmp_path / "notice.pdf"
    path.write_bytes(b"%PDF-1.7\ncontent")

    artifact = validate_acquired_artifact(
        AcquiredArtifact(path=path, file_name="notice.pdf", mime_type="application/pdf")
    )

    assert artifact.file_size_bytes == len(b"%PDF-1.7\ncontent")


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
    path = tmp_path / file_name
    path.write_bytes(content)

    with pytest.raises(ArtifactValidationError):
        validate_acquired_artifact(
            AcquiredArtifact(path=path, file_name=file_name, mime_type=mime_type)
        )


def test_acquisition_rejects_files_over_limit(tmp_path: Path) -> None:
    path = tmp_path / "large.pdf"
    path.write_bytes(b"%PDF-1.7" + b"x" * (25 * 1024 * 1024))

    with pytest.raises(ArtifactValidationError, match="size"):
        validate_acquired_artifact(
            AcquiredArtifact(path=path, file_name="large.pdf", mime_type="application/pdf")
        )


def test_acquisition_rejects_source_digest_mismatch(tmp_path: Path) -> None:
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
