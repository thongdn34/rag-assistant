"""A hash of what the eval cases send the model, so a change to it cannot merge on an old baseline.

Covered: the system prompt (with a fixed user, skill and experience), the notes and fixed tool results the
agent adds, the fences around untrusted text, the tool definitions the MCP servers publish, the contract
judgement and extraction instructions and schemas, the step limit, the output limit and the default model
ids. Not covered: the reflection, experience and minutes prompts (no case exercises them), tool result
formats, graph logic, the embedder model and library versions.

    python -m app.evals.fingerprint
"""

import asyncio
import hashlib
import json
import os
import uuid
from datetime import date
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.agent import prompts
from app.agent.graph import MAX_TOOL_STEPS
from app.agent.tools import llm_tool_name
from app.contracts import service as contracts
from app.core import fencing
from app.core.settings import Settings
from app.erp.service import UNCONFIRMED
from app.extraction import service as extraction
from app.extraction.schema import AcceptanceExtraction
from app.learning import RetrievedExperience, RetrievedSkill
from app.llm.chat import CHAT_MAX_TOKENS
from app.mcp_servers import create_servers

_FIXED_ID = uuid.UUID(int=1)


def _system_prompt() -> str:
    profile = prompts.UserProfile(
        full_name="Người Dùng Mẫu",
        username="mau",
        role="engineer",
        department="Khối Thi công (construction)",
        project_codes=("MHC-A",),
        today=date(2026, 1, 1),
    )
    skill = RetrievedSkill(_FIXED_ID, "Tên", "Mô tả", "Khi nào", "1. Bước", ("docs.search",))
    experience = RetrievedExperience(_FIXED_ID, "Tình huống", "Bài học", "do")
    return prompts.render_system_prompt(profile, [skill], [experience])


async def _tool_definitions() -> list[dict[str, Any]]:
    definitions: list[dict[str, Any]] = []
    # No database is touched: listing tools only reads their declarations.
    for server_name, server in create_servers(async_sessionmaker()).items():
        for tool in await server.list_tools():
            definitions.append(
                {
                    "name": llm_tool_name(f"{server_name}.{tool.name}"),
                    "description": tool.description,
                    "input_schema": tool.inputSchema,
                }
            )
    return sorted(definitions, key=lambda item: item["name"])


async def model_inputs() -> dict[str, Any]:
    fields = Settings.model_fields
    return {
        "system_prompt": _system_prompt(),
        "agent_messages": [
            prompts.STEP_LIMIT_NOTE,
            prompts.repair_note(invalid_tags=["a"], valid_tags=["b"]),
            prompts.repair_note(invalid_tags=[], valid_tags=[]),
            prompts.STEP_LIMIT_TOOL_MESSAGE,
            prompts.REJECTED_TOOL_MESSAGE,
            prompts.TOOL_UNAVAILABLE_MESSAGE,
            prompts.UNKNOWN_TOOL_MESSAGE,
            prompts.INVALID_ARGS_MESSAGE,
            UNCONFIRMED,
        ],
        "fences": [
            fencing.UNTRUSTED_NOTICE,
            fencing.MEETING_NOTICE,
            fencing.fence_document("nội dung", document_id=_FIXED_ID, page_no=1, title="Tài liệu"),
            fencing.fence_untrusted("nội dung", title="Biên bản"),
        ],
        "tools": await _tool_definitions(),
        "contract": [contracts.SYSTEM, contracts.ContractJudgement.model_json_schema()],
        "extraction": [extraction.EXTRACTION_SYSTEM, AcceptanceExtraction.model_json_schema()],
        # The code's defaults, not the environment: the gate is about what the repository ships.
        "models": [fields["llm_model"].default, fields["llm_light_model"].default],
        "limits": [MAX_TOOL_STEPS, CHAT_MAX_TOKENS],
    }


async def fingerprint() -> str:
    canonical = json.dumps(await model_inputs(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def current() -> str:
    """`fingerprint()` for a command line: listing the tools reads settings, so where no `.env` is loaded
    (a developer's shell) the development defaults apply. Nothing is served and no secret is used."""
    os.environ.setdefault("APP_ENV", "dev")
    return asyncio.run(fingerprint())


if __name__ == "__main__":
    print(current())
