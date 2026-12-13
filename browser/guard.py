"""What the browser may request. Pure code: no browser, no network.

One allowed origin (scheme, host and port). `GET`/`HEAD` on it; `POST` only for a body announced in advance
with `allow_post` (the login, and in a submit run the approved form), matched field by field, once.
Everything else is refused and recorded. The same guard class backs both enforcement layers: the
Playwright route and the egress proxy each hold their own instance.
"""

from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlsplit

MAX_BLOCKED = 50
MAX_URL_CHARS = 200


@dataclass(frozen=True)
class Origin:
    scheme: str
    host: str
    port: int

    @property
    def netloc(self) -> str:
        return self.host if self.port == 80 else f"{self.host}:{self.port}"

    @property
    def url(self) -> str:
        return f"{self.scheme}://{self.netloc}"


def split_url(url: str) -> tuple[Origin, str, str] | None:
    """`(origin, path, query)` of an http(s) URL; None for anything else or anything ambiguous."""
    if not url or any(char in url for char in "\\ \t\r\n\x00"):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or "@" in parts.netloc or not parts.hostname:
        return None
    default = 80 if scheme == "http" else 443
    return (
        Origin(scheme, parts.hostname.lower(), default if port is None else port),
        parts.path or "/",
        parts.query,
    )


def parse_origin(value: str) -> Origin:
    """The configured ERP origin. Plain http only, so that the egress proxy can read every request."""
    found = split_url(value)
    if found is None or found[1] != "/" or found[2] or found[0].scheme != "http":
        raise ValueError("ERP_ORIGIN must look like http://host:port")
    return found[0]


def safe_url(url: str) -> str:
    """A URL for the run record: no credentials, query or fragment (they could carry data), bounded."""
    found = split_url(url)
    if found is None:
        scheme = url.split(":", 1)[0][:16]
        return f"{scheme}: (không đọc được địa chỉ)"
    origin, path, _ = found
    return f"{origin.url}{path}"[:MAX_URL_CHARS]


@dataclass
class BlockedLog:
    """Refused requests of one run (both layers write here; duplicates are collapsed)."""

    items: list[dict[str, str]] = field(default_factory=list[dict[str, str]])

    def add(self, method: str, url: str, reason: str) -> None:
        item = {"method": method[:10], "url": safe_url(url), "reason": reason}
        if item not in self.items and len(self.items) < MAX_BLOCKED:
            self.items.append(item)


class RequestGuard:
    def __init__(self, origin: Origin) -> None:
        self.origin = origin
        self._posts: dict[str, list[tuple[str, str]]] = {}
        self.sent: set[str] = set()
        """Paths whose announced POST was let through."""

    def allow_post(self, path: str, fields: dict[str, str]) -> None:
        self._posts[path] = sorted(fields.items())

    def check(self, method: str, url: str, body: bytes | None = None) -> str | None:
        """None when the request may go out, else the reason code. An allowed POST is used up."""
        found = split_url(url)
        if found is None or found[0] != self.origin:
            return "off_origin"
        _, path, query = found
        if method in ("GET", "HEAD"):
            return None
        if method != "POST":
            return "method"
        if query or path not in self._posts:
            return "post_not_allowed"
        try:
            sent = parse_qsl(
                (body or b"").decode("utf-8"), keep_blank_values=True, strict_parsing=True, errors="strict"
            )
        except ValueError:
            return "post_body"
        if sorted(sent) != self._posts[path]:
            return "post_body"
        del self._posts[path]
        self.sent.add(path)
        return None
