"""Post an operations alert to ALERT_WEBHOOK_URL (used by `deploy/nightly.sh`).

Run: `python -m scripts.send_alert "text"` (api container). Without a webhook it does nothing.
"""

import argparse
import sys

import httpx

from app.core.settings import get_settings


def send(text: str) -> bool:
    """True when the alert was posted or no webhook is configured."""
    url = get_settings().alert_webhook_url
    if url is None:
        print("ALERT_WEBHOOK_URL is not set; no alert sent", file=sys.stderr)
        return True
    try:
        httpx.post(url.get_secret_value(), json={"text": text}, timeout=10).raise_for_status()
    except Exception as exc:  # the URL is a secret and error messages quote it: print the type only
        print(f"alert failed: {type(exc).__name__}", file=sys.stderr)
        return False
    return True


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Post an alert to ALERT_WEBHOOK_URL.")
    parser.add_argument("text")
    args = parser.parse_args(argv)
    sys.exit(0 if send(args.text) else 1)


if __name__ == "__main__":
    main()
