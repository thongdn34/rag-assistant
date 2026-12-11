"""Structured schema for scanned acceptance records (biên bản nghiệm thu).

Shared by the synthetic document generator (ground truth) and the extraction pipeline (LLM output schema).
Field descriptions become the JSON-schema descriptions shown to the model, so keep them precise.
"""

import uuid
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AcceptanceResult = Literal["dat", "khong_dat", "dat_co_dieu_kien"]


class Participant(BaseModel):
    """A person taking part in the acceptance inspection (thành phần tham gia nghiệm thu)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Full name of the participant (họ và tên).")
    organization: str = Field(description="Organization the participant represents (đơn vị).")
    role: str = Field(description="Position or role of the participant (chức vụ / vai trò).")


class AcceptanceRecord(BaseModel):
    """A construction work acceptance record (biên bản nghiệm thu công việc xây dựng)."""

    model_config = ConfigDict(extra="forbid")

    record_no: str = Field(description="Record number as printed on the document (số biên bản).")
    project_code: str = Field(description="Internal project code, e.g. 'MHC-A' (mã dự án).")
    project_name: str = Field(description="Project / construction works name (tên công trình).")
    work_item: str = Field(description="Work item being accepted (hạng mục / công việc nghiệm thu).")
    location: str = Field(description="Location of the work, e.g. 'Móng M3, trục C-4' (vị trí).")
    inspection_date: date = Field(description="Date of the inspection, ISO format (thời gian nghiệm thu).")
    participants: list[Participant] = Field(
        description="People who took part in the inspection (thành phần trực tiếp nghiệm thu)."
    )
    standards: list[str] = Field(
        description="Standards and documents the acceptance is based on, by number (căn cứ nghiệm thu)."
    )
    result: AcceptanceResult = Field(
        description=(
            "Acceptance conclusion (kết luận): 'dat' = accepted (đạt), 'khong_dat' = rejected (không đạt), "
            "'dat_co_dieu_kien' = accepted with conditions (đạt có điều kiện)."
        )
    )
    defects: list[str] = Field(
        description="Defects or non-conformities found (tồn tại / sai sót); empty if none."
    )
    next_steps: str | None = Field(
        default=None,
        description="Required follow-up actions, or null if none (yêu cầu / kiến nghị tiếp theo).",
    )


# --- extraction (LLM output and API result) -------------------------------------------------------

CONFIDENCE_FIELDS: tuple[str, ...] = tuple(AcceptanceRecord.model_fields)


class AcceptanceRecordDraft(AcceptanceRecord):
    """An extracted record before the user reviews it: the inspection date may be unreadable (None).

    Saving requires a complete `AcceptanceRecord`.
    """

    inspection_date: date | None = Field(  # pyright: ignore[reportIncompatibleVariableOverride]
        description="Date of the inspection, or null when it could not be read (thời gian nghiệm thu)."
    )


class RecordReading(BaseModel):
    """The record as read from the document by the model (dates kept as text, parsed afterwards)."""

    model_config = ConfigDict(extra="forbid")

    record_no: str = Field(description="Record number exactly as printed (số biên bản); empty if absent.")
    project_code: str = Field(
        description="Internal project code such as 'MHC-A' (mã dự án), exactly as printed; empty if absent."
    )
    project_name: str = Field(description="Project / construction works name (tên công trình).")
    work_item: str = Field(description="Work item being accepted (hạng mục / công việc nghiệm thu).")
    location: str = Field(description="Location of the work (vị trí), as printed.")
    inspection_date: str = Field(
        description=(
            "Inspection date (thời gian nghiệm thu) as ISO 'YYYY-MM-DD' when it can be read with certainty; "
            "otherwise the date text exactly as printed; empty string if absent."
        )
    )
    participants: list[Participant] = Field(
        description="People who took part in the inspection (thành phần trực tiếp nghiệm thu)."
    )
    standards: list[str] = Field(description="Standards and documents cited, by number (căn cứ nghiệm thu).")
    result: AcceptanceResult = Field(
        description=(
            "Conclusion (kết luận): 'dat' = đạt, 'khong_dat' = không đạt, "
            "'dat_co_dieu_kien' = đạt có điều kiện."
        )
    )
    defects: list[str] = Field(description="Defects found (tồn tại / sai sót), one per item; empty if none.")
    next_steps: str | None = Field(
        description="Required follow-up (yêu cầu tiếp theo), or null if none is stated."
    )


class FieldConfidences(BaseModel):
    """Model confidence (0.0–1.0) that each field was read correctly from the document."""

    model_config = ConfigDict(extra="forbid")

    record_no: float
    project_code: float
    project_name: float
    work_item: float
    location: float
    inspection_date: float
    participants: float
    standards: float
    result: float
    defects: float
    next_steps: float


class AcceptanceExtraction(BaseModel):
    """Structured-output schema of the extraction call."""

    model_config = ConfigDict(extra="forbid")

    record: RecordReading
    confidences: FieldConfidences = Field(
        description=(
            "Per-field confidence from 0.0 to 1.0 that the value matches the document. Use below 0.7 for "
            "anything partly illegible, guessed or inferred."
        )
    )
    issues: list[str] = Field(
        description=(
            "Short notes in Vietnamese about problems reading the document (illegible parts, missing "
            "fields, ambiguities); empty if none."
        )
    )


class ExtractionResult(BaseModel):
    """`POST /extract/acceptance-record` and `extract.acceptance_record` result (SPEC §7)."""

    document_id: uuid.UUID
    record: AcceptanceRecordDraft
    confidences: dict[str, float]
    """Per top-level field of `AcceptanceRecord`, 0.0–1.0; below 0.7 means "kiểm tra lại"."""
    warnings: list[str]
