from vouch.ingestion import AttachmentMetadata
from vouch.logger import get_logger

from docling.document_converter import DocumentConverter

logger = get_logger(__name__)

def parse_attachments(attachments: list[AttachmentMetadata]):
    converter = DocumentConverter()
    combined_text = ""

    for attachment in attachments:
        if attachment.file_path is not None:
            try:
                result = converter.convert(attachment.file_path)
                combined_text += f"\n{result.document.export_to_markdown()}"
            except Exception as error:
                logger.warning(
                    "Attachment parsing failed",
                    extra={
                        "event": "attachment.parse_failed",
                        "component": "docling",
                        "error_category": type(error).__name__,
                    },
                )

        else:
            logger.warning("Attachment has no file path", extra={"event": "attachment.path_missing", "component": "docling", "file_name": attachment.file_name})

    return combined_text
