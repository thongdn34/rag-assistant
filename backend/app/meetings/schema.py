"""Minutes of a meeting: what the model returns (`MinutesDraft`) and what is stored (`Minutes`).

The model only reports what it heard and on which transcript line; code turns that into timestamps,
employee links, RFI links and dates (`linking.py`, `service.assemble_minutes`).
"""

from datetime import date
from typing import Literal

from pydantic import BaseModel


class DecisionDraft(BaseModel):
    text: str
    line: int


class ActionDraft(BaseModel):
    task: str
    owner: str
    """Name as said, e.g. "anh Bảo"; empty when nobody was named."""
    due_text: str
    """Deadline phrase as said, e.g. "ngày 14 tháng 12"; empty when none."""
    line: int


class MinutesDraft(BaseModel):
    summary: str
    decisions: list[DecisionDraft]
    action_items: list[ActionDraft]


class EmployeeRef(BaseModel):
    code: str
    full_name: str
    title: str


class RfiRef(BaseModel):
    number: int
    title: str
    status: str
    match: Literal["number", "title"]


class Decision(BaseModel):
    text: str
    at: float | None
    """Seconds into the recording."""


class ActionItem(BaseModel):
    task: str
    owner: str
    employee: EmployeeRef | None
    due_text: str
    due_date: date | None
    rfis: list[RfiRef]
    at: float | None
    notes: list[str]


class Minutes(BaseModel):
    summary: str
    decisions: list[Decision]
    action_items: list[ActionItem]
    warnings: list[str]
