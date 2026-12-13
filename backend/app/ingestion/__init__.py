"""Document ingestion: text extraction / OCR, chunking, embedding, storage."""

from app.ingestion.chunking import CHUNK_CHARS, OVERLAP_CHARS, Chunk, chunk_pages, embedding_text, split_text
from app.ingestion.extract import (
    MAX_IMAGE_PIXELS,
    PDF_MIME,
    SUPPORTED_MIMES,
    ImageTooLargeError,
    PageContent,
    TooMuchTextError,
    UnsupportedFileError,
    check_image_size,
    sniff_mime,
)
from app.ingestion.pipeline import (
    Registration,
    fail_interrupted_documents,
    ingest_document,
    process_document,
    register_document,
    resolve_data_path,
    safe_filename,
    sha256_file,
)
from app.ingestion.sandbox import (
    FILE_ERRORS,
    SYSTEM_FAILURE,
    SandboxError,
    count_pdf_pages,
    extract_pages,
)

__all__ = [
    "CHUNK_CHARS",
    "FILE_ERRORS",
    "SYSTEM_FAILURE",
    "MAX_IMAGE_PIXELS",
    "OVERLAP_CHARS",
    "PDF_MIME",
    "SUPPORTED_MIMES",
    "Chunk",
    "ImageTooLargeError",
    "PageContent",
    "Registration",
    "SandboxError",
    "TooMuchTextError",
    "UnsupportedFileError",
    "check_image_size",
    "chunk_pages",
    "count_pdf_pages",
    "embedding_text",
    "extract_pages",
    "fail_interrupted_documents",
    "ingest_document",
    "process_document",
    "register_document",
    "resolve_data_path",
    "safe_filename",
    "sha256_file",
    "sniff_mime",
    "split_text",
]
