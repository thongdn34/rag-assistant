"""Structured schema for scanned acceptance records (biên bản nghiệm thu).

Shared by the synthetic document generator (ground truth) and the extraction pipeline (LLM output schema).
Field descriptions become the JSON-schema descriptions shown to the model, so keep them precise.
"""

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
