"""Optional Langfuse tracing of agent runs (off unless both Langfuse keys are set).

Traces leave this system, so by default nothing derived from what users typed, tool arguments and results,
model output or exception messages is sent: Langfuse gets the run's shape (nodes, model calls, timings,
token counts, error types). `LANGFUSE_CAPTURE_CONTENT=true` sends prompts, tool results and answers, which
include HR data.

With content off, the client's `mask` alone is not enough (checked against langfuse 5.3.0), so:

- `mask` replaces inputs, outputs and metadata;
- `RedactingCallbackHandler` reduces an error (also a LangGraph interrupt, whose text holds the write
  tool's arguments) to its class name, and drops the content of a failed tool message: both become the
  status message and the span status, which `mask` never sees;
- `keep_run_shape` removes every attribute not on an allow list from each exported span (trace metadata,
  tags and user/session ids skip `mask`, and other libraries, e.g. the Anthropic SDK, emit spans too);
- media upload is off: a `data:` URI in a value is uploaded to Langfuse before `mask` runs.
"""

import os
import re
from functools import lru_cache
from typing import Any, Literal
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import ToolMessage
from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from langfuse.types import MaskOtelSpansParams, MaskOtelSpansResult, OtelSpanPatch

from app.core.settings import Settings

REDACTED = "[redacted]"

_PREFIX = "langfuse.observation."
_CONTENT_ATTRIBUTES = frozenset({_PREFIX + "input", _PREFIX + "output", _PREFIX + "metadata"})
_STATUS_MESSAGE = _PREFIX + "status_message"
_SHAPE_ATTRIBUTES = frozenset(
    {
        _PREFIX + "type",
        _PREFIX + "level",
        _PREFIX + "completion_start_time",
        _PREFIX + "model.name",
        _PREFIX + "usage_details",
        _PREFIX + "cost_details",
        "langfuse.environment",
        "langfuse.release",
        "langfuse.version",
        "langfuse.internal.as_root",
        "langfuse.internal.is_app_root",
        "gen_ai.operation.name",
        "gen_ai.provider.name",
        "gen_ai.request.model",
        "gen_ai.response.model",
        "error.type",
    }
)
_SHAPE_PREFIXES = ("gen_ai.usage.",)
_TYPE_NAME = re.compile(r"[A-Za-z_]\w{0,80}")


def redact_all(*, data: Any, **_: Any) -> Any:
    """Langfuse `mask` hook: drop the value whatever it is."""
    return REDACTED


def keep_run_shape(*, params: MaskOtelSpansParams) -> MaskOtelSpansResult:
    """Langfuse `mask_otel_spans` hook: what is not known to be shape does not leave. (If this raises,
    Langfuse drops the whole batch.)"""
    patches: dict[Any, OtelSpanPatch] = {}
    for identifier, span in params.spans.items():
        delete: list[str] = []
        replace: dict[str, str] = {}
        for key, value in span.attributes.items():
            if key in _CONTENT_ATTRIBUTES:
                replace[key] = REDACTED
            elif key == _STATUS_MESSAGE:
                if not (isinstance(value, str) and _TYPE_NAME.fullmatch(value)):
                    replace[key] = REDACTED
            elif not (key in _SHAPE_ATTRIBUTES or key.startswith(_SHAPE_PREFIXES)):
                delete.append(key)
        patches[identifier] = OtelSpanPatch(delete_attributes=tuple(delete), set_attributes=replace)
    return MaskOtelSpansResult(span_patches=patches)


class RedactingCallbackHandler(CallbackHandler):
    """Langfuse handler for content capture off (see the module docstring)."""

    def _get_error_level_and_status_message(
        self, error: BaseException
    ) -> tuple[Literal["DEFAULT", "ERROR"], str]:
        # Private in the SDK; `tests/db/test_demo_tracing.py` fails if an upgrade stops calling it.
        level, _ = super()._get_error_level_and_status_message(error)
        return level, type(error).__name__

    def on_tool_end(
        self, output: Any, *, run_id: UUID, parent_run_id: UUID | None = None, **kwargs: Any
    ) -> Any:
        if isinstance(output, ToolMessage):
            output = output.model_copy(update={"content": REDACTED, "artifact": None})
        return super().on_tool_end(output, run_id=run_id, parent_run_id=parent_run_id, **kwargs)


@lru_cache
def _client(public_key: str, secret_key: str, host: str, capture_content: bool) -> Langfuse:
    if not capture_content:
        # Read by the SDK when the client is constructed.
        os.environ["LANGFUSE_MEDIA_UPLOAD_ENABLED"] = "false"
    return Langfuse(
        public_key=public_key,
        secret_key=secret_key,
        base_url=host,
        mask=None if capture_content else redact_all,
        mask_otel_spans=None if capture_content else keep_run_shape,
    )


def tracing_callbacks(settings: Settings) -> list[BaseCallbackHandler]:
    """Callbacks for a graph run: the Langfuse handler when configured, else nothing."""
    public_key, secret_key = settings.langfuse_public_key, settings.langfuse_secret_key
    if not public_key or secret_key is None:
        return []
    capture = settings.langfuse_capture_content
    _client(public_key, secret_key.get_secret_value(), settings.langfuse_host, capture)
    handler = CallbackHandler if capture else RedactingCallbackHandler
    return [handler(public_key=public_key)]


def shutdown_tracing(settings: Settings) -> None:
    """Send what is still buffered (called when the api stops)."""
    public_key, secret_key = settings.langfuse_public_key, settings.langfuse_secret_key
    if public_key and secret_key is not None:
        _client(
            public_key,
            secret_key.get_secret_value(),
            settings.langfuse_host,
            settings.langfuse_capture_content,
        ).shutdown()
