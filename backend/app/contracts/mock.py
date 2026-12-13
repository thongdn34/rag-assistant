"""Deterministic mock responder for `ContractJudgement` (LLM_PROVIDER=mock).

It judges the items passed in the request context (`items`: key, status, title, both bodies): missing and
added clauses deviate, a changed clause deviates when a quantity differs. Money, penalty, retention and
warranty clauses are `high`.
"""

import json
import re
from typing import Any

from app.contracts.schema import ClauseJudgement, ContractJudgement, Severity
from app.core.text import fold_diacritics
from app.llm.structured import StructuredRequest

_HIGH_RE = re.compile(r"thanh toan|phat|giu lai|bao hanh|an toan")
_QUANTITY_RE = re.compile(r"\d+(?:[.,]\d+)*\s*(?:%|ngày làm việc|ngày|tháng|năm|giờ)")


def _quantities(text: str) -> list[str]:
    return [" ".join(found.split()) for found in _QUANTITY_RE.findall(text)]


def _judge(item: dict[str, Any]) -> ClauseJudgement:
    status = str(item["status"])
    severity: Severity = "high" if _HIGH_RE.search(fold_diacritics(str(item["title"])).lower()) else "medium"
    deviates = True
    if status == "missing":
        explanation = "Hợp đồng không có điều khoản này dù mẫu yêu cầu."
    elif status == "added":
        explanation = "Điều khoản này không có trong mẫu của công ty; cần pháp chế xem xét."
    else:
        template = _quantities(str(item["template"]))
        contract = _quantities(str(item["contract"]))
        only_contract = [value for value in contract if value not in template]
        only_template = [value for value in template if value not in contract]
        if only_contract or only_template:
            explanation = (
                f"Hợp đồng ghi {', '.join(only_contract) or '(không nêu)'}; "
                f"mẫu ghi {', '.join(only_template) or '(không nêu)'}."
            )
        else:
            deviates, severity = False, "low"
            explanation = "Khác câu chữ, không đổi số liệu."
    return ClauseJudgement(
        key=str(item["key"]), deviates=deviates, severity=severity, explanation=explanation
    )


def mock_contract_judgement(request: StructuredRequest[Any]) -> ContractJudgement:
    items: list[dict[str, Any]] = json.loads(request.context.get("items", "[]"))
    return ContractJudgement(judgements=[_judge(item) for item in items])
