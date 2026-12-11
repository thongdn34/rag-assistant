"""Deterministic mock responder for `AcceptanceExtraction` (LLM_PROVIDER=mock).

When the document's sha256 (request context `sha256`) is one of the seed acceptance scans in
`SEED_DIR/manifest.yaml` (or the text-layer original of one, `originals/<name>.pdf`, used by host tests
without Tesseract), the ground-truth JSON is returned with confidence 0.95 per field; record 002 reports
0.65 for `location` so the UI shows a "kiểm tra lại" field. Any other document gets a minimal
low-confidence reading and an issue note.
"""

import hashlib
import json
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel

from app.core.settings import get_settings
from app.extraction.schema import AcceptanceExtraction, AcceptanceRecord, FieldConfidences, RecordReading
from app.llm.structured import StructuredRequest

MOCK_CONFIDENCE = 0.95
REVIEW_FIELDS: dict[str, dict[str, float]] = {"002/BBNT-MHC-A": {"location": 0.65}}
UNKNOWN_DOCUMENT_ISSUE = (
    "Không nhận dạng được mẫu biên bản (chế độ mô phỏng); vui lòng nhập và kiểm tra thủ công."
)


class _AcceptanceEntry(BaseModel):
    file: str
    ground_truth: str


class _AcceptanceManifest(BaseModel):
    acceptance: list[_AcceptanceEntry] = []


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@lru_cache(maxsize=4)
def _ground_truth_by_sha(seed_dir: Path) -> dict[str, AcceptanceRecord]:
    manifest = seed_dir / "manifest.yaml"
    if not manifest.is_file():
        return {}
    entries = _AcceptanceManifest.model_validate(yaml.safe_load(manifest.read_text(encoding="utf-8")) or {})
    result: dict[str, AcceptanceRecord] = {}
    for entry in entries.acceptance:
        scan = seed_dir / entry.file
        truth = AcceptanceRecord.model_validate(
            json.loads((seed_dir / entry.ground_truth).read_text(encoding="utf-8"))
        )
        original = seed_dir / "originals" / f"{scan.stem.removesuffix('-scan')}{scan.suffix}"
        for path in (scan, original):
            if path.is_file():
                result[_sha256(path)] = truth
    return result


def ground_truth_for(sha256: str | None) -> AcceptanceRecord | None:
    if not sha256:
        return None
    return _ground_truth_by_sha(get_settings().seed_dir.resolve()).get(sha256)


def mock_acceptance_extraction(request: StructuredRequest[AcceptanceExtraction]) -> AcceptanceExtraction:
    truth = ground_truth_for(request.context.get("sha256"))
    if truth is None:
        reading = RecordReading(
            record_no="",
            project_code="",
            project_name="",
            work_item="",
            location="",
            inspection_date="",
            participants=[],
            standards=[],
            result="dat",
            defects=[],
            next_steps=None,
        )
        low = dict.fromkeys(FieldConfidences.model_fields, 0.2)
        return AcceptanceExtraction(
            record=reading,
            confidences=FieldConfidences.model_validate(low),
            issues=[UNKNOWN_DOCUMENT_ISSUE],
        )
    data = truth.model_dump(mode="json")
    confidences = dict.fromkeys(FieldConfidences.model_fields, MOCK_CONFIDENCE)
    confidences.update(REVIEW_FIELDS.get(truth.record_no, {}))
    return AcceptanceExtraction(
        record=RecordReading.model_validate(data),
        confidences=FieldConfidences.model_validate(confidences),
        issues=[],
    )
