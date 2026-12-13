import logging

from app.core.logging import configure_logging


def _access(path: str) -> str:
    """The line uvicorn's access logger would print for `path`, after our filters."""
    logger = logging.getLogger("uvicorn.access")
    record = logger.makeRecord(
        logger.name,
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "GET", path, "1.1", 302),
        None,
    )
    assert logger.filter(record)
    return record.getMessage()


def test_the_access_log_drops_the_query_of_the_sso_callback() -> None:
    configure_logging()
    configure_logging()  # one filter, however often
    assert len(logging.getLogger("uvicorn.access").filters) == 1
    line = _access("/auth/oidc/callback?code=SECRET-CODE&state=SECRET-STATE")
    assert "SECRET" not in line and "/auth/oidc/callback HTTP" in line
    assert "SECRET" not in _access("/api/auth/oidc/callback?error=x&error_description=SECRET")
    assert "page=2" in _access("/admin/runs?page=2")
