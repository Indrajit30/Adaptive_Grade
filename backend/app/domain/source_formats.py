"""Supported submission formats; filenames never determine the source type."""

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
SUBMISSION_MIMES = {
    "text/plain": "txt",
    "application/pdf": "pdf",
    "image/png": "png",
    "image/jpeg": "jpg",
    DOCX_MIME: "docx",
}


def source_mime(content: bytes) -> str | None:
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"PK\x03\x04"):
        return DOCX_MIME  # The bounded worker validates the complete DOCX package.
    return None
