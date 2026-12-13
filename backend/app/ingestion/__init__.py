"""Document ingestion: text extraction / OCR, chunking, embedding, storage."""

from app.ingestion.chunking import CHUNK_CHARS, OVERLAP_CHARS, Chunk, chunk_pages, embedding_text, split_text
from app.ingestion.extract import (
    SUPPORTED_MIMES,
    PageContent,
    UnsupportedFileError,
    count_pages,
    extract_pages,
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

__all__ = [
    "CHUNK_CHARS",
    "OVERLAP_CHARS",
    "SUPPORTED_MIMES",
    "Chunk",
    "PageContent",
    "Registration",
    "UnsupportedFileError",
    "chunk_pages",
    "count_pages",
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
