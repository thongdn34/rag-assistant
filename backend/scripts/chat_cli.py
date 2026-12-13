"""Talk to the running api like the web client does: log in, start a run, follow its SSE events.

    cd backend && uv run python -m scripts.chat_cli --user an.nguyen \\
        --message "Tiêu chuẩn nghiệm thu bê tông móng của dự án MHC-A là gì?"

Prints one condensed line per event (deltas are counted, not printed). When the run asks for approval,
`--approve` / `--reject [--comment ...]` decide automatically; without either flag the script asks on
the terminal. The stream reconnects with `Last-Event-ID` if the connection drops. Exit code 0 when the
run completed, 1 otherwise.

Demo sign-on only: it logs in with a demo account, and SSO has no machine login.
"""

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass, field
from typing import Any

import httpx

TERMINAL = {"run.completed", "run.failed"}


@dataclass
class Follow:
    last_seq: int = 0
    deltas: int = 0
    delta_chars: int = 0
    outcome: str | None = None
    decided: set[str] = field(default_factory=lambda: set[str]())


def _short(value: Any, limit: int = 160) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _print_event(seq: int, type_: str, data: dict[str, Any], state: Follow) -> None:
    step = data.get("step")
    prefix = f"{seq:>3} {type_:<18}"
    if type_ == "message.delta":
        state.deltas += 1
        state.delta_chars += len(str(data.get("text", "")))
        return
    if type_ == "step.started":
        print(f"{prefix} #{step} {data.get('kind')}")
    elif type_ == "context.loaded":
        skills = [s.get("name") for s in data.get("skills", [])]
        print(f"{prefix} skills={skills} experiences={len(data.get('experiences', []))}")
    elif type_ == "tool.call":
        print(f"{prefix} #{step} {data.get('tool')} {_short(data.get('args'))}")
    elif type_ == "tool.result":
        status = "ok" if data.get("ok") else "error"
        print(f"{prefix} #{step} {data.get('tool')} {status}: {_short(data.get('summary', ''))}")
    elif type_ == "tool.denied":
        print(f"{prefix} #{step} {data.get('tool')} DENIED: {_short(data.get('reason', ''))}")
    elif type_ == "approval.required":
        print(f"{prefix} #{step} {data.get('tool')}: {data.get('summary')}")
        print(f"{'':>22} approval_id={data.get('approval_id')} args={_short(data.get('args'), 400)}")
    elif type_ == "approval.resolved":
        verdict = "approved" if data.get("approve") else "rejected"
        comment = f" ({data.get('comment')})" if data.get("comment") else ""
        print(f"{prefix} #{step} {data.get('tool')} {verdict}{comment}")
    elif type_ == "message.final":
        print(f"{prefix} ({state.deltas} deltas, {state.delta_chars} chars streamed)")
        print("-" * 72)
        print(data.get("text", ""))
        for citation in data.get("citations", []):
            where = f"{citation['title']} · tr. {citation['page']}"
            print(f"  [{citation['n']}] {where} ({citation['document_id']})")
        print("-" * 72)
    elif type_ == "run.completed":
        print(
            f"{prefix} steps={data.get('steps')} tokens={data.get('tokens_in')}/{data.get('tokens_out')} "
            f"cost_usd={data.get('cost_usd')} latency_ms={data.get('latency_ms')}"
        )
    else:
        print(f"{prefix} {_short(data)}")


async def _decide(args: argparse.Namespace) -> tuple[bool, str | None]:
    if args.approve or args.reject:
        return bool(args.approve), args.comment
    if not sys.stdin.isatty():
        raise SystemExit("approval required: rerun with --approve or --reject")
    answer = await asyncio.to_thread(input, "Duyệt thao tác này? [y/N] ")
    comment = None
    if answer.strip().lower() not in ("y", "yes", "c", "co", "có"):
        comment = (await asyncio.to_thread(input, "Lý do (tuỳ chọn): ")).strip() or None
        return False, comment
    return True, None


async def _follow(client: httpx.AsyncClient, run_id: str, args: argparse.Namespace, state: Follow) -> None:
    headers = {"Accept": "text/event-stream"}
    if state.last_seq:
        headers["Last-Event-ID"] = str(state.last_seq)
    async with client.stream("GET", f"/chat/runs/{run_id}/events", headers=headers, timeout=None) as resp:
        resp.raise_for_status()
        fields: dict[str, str] = {}
        async for line in resp.aiter_lines():
            if line.startswith(":"):
                continue  # heartbeat
            if line:
                key, _, value = line.partition(":")
                fields[key] = value.removeprefix(" ")
                continue
            if "event" not in fields:
                fields = {}
                continue
            seq, type_, data = int(fields["id"]), fields["event"], json.loads(fields.get("data") or "{}")
            fields = {}
            state.last_seq = seq
            _print_event(seq, type_, data, state)
            if type_ == "approval.required" and data["approval_id"] not in state.decided:
                state.decided.add(data["approval_id"])
                approve, comment = await _decide(args)
                response = await client.post(
                    f"/chat/runs/{run_id}/approval", json={"approve": approve, "comment": comment}
                )
                if response.status_code != 200:
                    print(f"approval failed: {response.status_code} {response.text}", file=sys.stderr)
            if type_ in TERMINAL:
                state.outcome = type_
                return


async def main(args: argparse.Namespace) -> int:
    async with httpx.AsyncClient(base_url=args.base_url, timeout=30) as client:
        login = await client.post("/auth/demo-login", json={"username": args.user})
        login.raise_for_status()
        client.headers["Authorization"] = f"Bearer {login.json()['token']}"
        body: dict[str, Any] = {"message": args.message}
        if args.conversation:
            body["conversation_id"] = args.conversation
        created = await client.post("/chat/runs", json=body)
        if created.status_code != 201:
            print(f"cannot start run: {created.status_code} {created.text}", file=sys.stderr)
            return 1
        run_id = created.json()["run_id"]
        print(f"user={args.user} run={run_id} conversation={created.json()['conversation_id']}")
        state = Follow()
        for _ in range(args.reconnects + 1):
            try:
                await _follow(client, run_id, args, state)
            except httpx.TransportError as exc:
                print(f"stream dropped ({type(exc).__name__}); reconnecting after {state.last_seq}")
                continue
            if state.outcome:
                break
        return 0 if state.outcome == "run.completed" else 1


def _parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--user", required=True, help="demo username, e.g. an.nguyen")
    parser.add_argument("--message", required=True)
    parser.add_argument("--conversation", help="continue this conversation id")
    parser.add_argument("--base-url", default="http://localhost:8000")
    decision = parser.add_mutually_exclusive_group()
    decision.add_argument("--approve", action="store_true", help="approve every approval request")
    decision.add_argument("--reject", action="store_true", help="reject every approval request")
    parser.add_argument("--comment", help="comment sent with the decision")
    parser.add_argument("--reconnects", type=int, default=3)
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(_parse())))
