"""structlog JSON logging configuration."""

import logging
import sys

import structlog


class _HideCallbackQuery(logging.Filter):
    """uvicorn's access log prints the whole path; the SSO callback's query holds the authorization code."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(path := args[2], str):
            bare = path.partition("?")[0]
            if bare.endswith("/auth/oidc/callback"):
                record.args = (*args[:2], bare, *args[3:])
        return True


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    # httpx logs every request URL at INFO, and the alert webhook URL is a secret.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(existing, _HideCallbackQuery) for existing in access.filters):
        access.addFilter(_HideCallbackQuery())
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelNamesMapping()[level]),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
