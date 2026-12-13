"""Call the admin API of the running api from the terminal (logs in as an admin demo user, so it works with
demo sign-on only; SSO has no machine login).

    cd backend && uv run python -m scripts.admin_cli skills --status draft
    uv run python -m scripts.admin_cli approve-skill <skill_id>
    uv run python -m scripts.admin_cli metrics

Commands: `runs`, `skills [--status]`, `approve-skill <id>`, `reject-skill <id>`, `experiences [--status]`,
`approve-experience <id>`, `reject-experience <id>`, `costs [--group-by department|day] [--month YYYY-MM]`,
`metrics [--month YYYY-MM]`. Prints the JSON response; exit code 1 on an HTTP error.
"""

import argparse
import asyncio
import json
import sys
from typing import Any

import httpx

ACTIONS = {
    "approve-skill": ("skills", "approve"),
    "reject-skill": ("skills", "reject"),
    "approve-experience": ("experiences", "approve"),
    "reject-experience": ("experiences", "reject"),
}


def _request(args: argparse.Namespace) -> tuple[str, str, dict[str, Any]]:
    params: dict[str, Any] = {}
    if args.command in ACTIONS:
        kind, action = ACTIONS[args.command]
        return "POST", f"/admin/{kind}/{args.id}/{action}", params
    if args.command in ("skills", "experiences"):
        if args.status:
            params["status"] = args.status
        return "GET", f"/admin/{args.command}", params
    if args.command == "costs":
        params["group_by"] = args.group_by
    if args.command in ("costs", "metrics") and args.month:
        params["month"] = args.month
    if args.command == "runs":
        params["page_size"] = args.limit
    return "GET", f"/admin/{args.command}", params


async def main(args: argparse.Namespace) -> int:
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30) as client:
        login = await client.post("/auth/demo-login", json={"username": args.user})
        login.raise_for_status()
        client.headers["Authorization"] = f"Bearer {login.json()['token']}"
        method, path, params = _request(args)
        response = await client.request(method, path, params=params)
        try:
            body: Any = response.json()
        except ValueError:
            body = response.text
        print(json.dumps(body, ensure_ascii=False, indent=2))
        return 0 if response.is_success else 1


def _parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--user", default="minh.le", help="admin demo username")
    parser.add_argument("--base-url", default="http://localhost:8000")
    sub = parser.add_subparsers(dest="command", required=True)
    runs = sub.add_parser("runs")
    runs.add_argument("--limit", type=int, default=20)
    for name in ("skills", "experiences"):
        listing = sub.add_parser(name)
        listing.add_argument("--status", choices=["draft", "approved", "rejected", "retired"])
    for name in ACTIONS:
        sub.add_parser(name).add_argument("id")
    costs = sub.add_parser("costs")
    costs.add_argument("--group-by", choices=["department", "day"], default="department")
    costs.add_argument("--month")
    sub.add_parser("metrics").add_argument("--month")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(_parse())))
