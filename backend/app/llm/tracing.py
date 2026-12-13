"""Optional Langfuse tracing of agent runs (off unless both Langfuse keys are set).

Traces leave this system, so by default every input, output and metadata value is replaced before it is
sent: Langfuse gets the run's shape (nodes, model calls, timings, token counts), not what was said.
`LANGFUSE_CAPTURE_CONTENT=true` sends prompts, tool results and answers, which include HR data.
"""

from functools import lru_cache
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langfuse import Langfuse
from langfuse.langchain import CallbackHandler

from app.core.settings import Settings

REDACTED = "[redacted]"


def redact_all(*, data: Any, **_: Any) -> Any:
    """Langfuse `mask` hook: drop the value whatever it is."""
    return REDACTED


@lru_cache
def _client(public_key: str, secret_key: str, host: str, capture_content: bool) -> Langfuse:
    return Langfuse(
        public_key=public_key,
        secret_key=secret_key,
        base_url=host,
        mask=None if capture_content else redact_all,
    )


def tracing_callbacks(settings: Settings) -> list[BaseCallbackHandler]:
    """Callbacks for a graph run: the Langfuse handler when configured, else nothing."""
    public_key, secret_key = settings.langfuse_public_key, settings.langfuse_secret_key
    if not public_key or secret_key is None:
        return []
    _client(
        public_key, secret_key.get_secret_value(), settings.langfuse_host, settings.langfuse_capture_content
    )
    return [CallbackHandler(public_key=public_key)]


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
