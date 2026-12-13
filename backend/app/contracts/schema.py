"""Structured output of the judgement call (the only part of a comparison the model decides)."""

from typing import Literal

from pydantic import BaseModel

Severity = Literal["high", "medium", "low"]


class ClauseJudgement(BaseModel):
    key: str
    deviates: bool
    severity: Severity
    explanation: str


class ContractJudgement(BaseModel):
    judgements: list[ClauseJudgement]
