# Personal data and retention policy

Status: DRAFT, not reviewed or approved. **No period below is in force**: every one ships as 0 (keep).
Approved by:
Date:

## Proposed periods

| Setting | Proposed days | What goes |
|---|---|---|
| `RETENTION_CHAT_DAYS` | 180 | conversations idle for that long: messages, steps, ratings, checkpoints, events but the terminal one |
| `RETENTION_CHECKPOINT_DAYS` | 1 | the agent's working state of runs that ended (unredacted tool results) |
| `RETENTION_MEETING_DAYS` | 365 | meeting transcripts and minutes |
| `RETENTION_ERP_SCREENSHOT_DAYS` | 90 | screenshots of the ERP forms |
| `RETENTION_AUDIT_DAYS` | 365 | audit rows and ERP run records. Under about 120 days the quarterly access review cannot cover a whole quarter |

Set them in `.env`; `deploy/nightly.sh` applies them after each successful backup (`deploy/README.md`, "Retention").
`python -m scripts.retention` shows what would go without deleting it. Deletion cannot be undone except from a backup.

## What the job does not remove

- `runs` rows: user id, status, tokens, cost and times remain, so a person's amount of use stays visible
  (pseudonymous, not anonymous).
- Uploaded documents and their page images, learned skills and experiences (drafts too), acceptance records, RFIs,
  leave requests, staff and salary records. Names inside any of these stay. An admin or operator removes them by hand;
  most of them have no delete function in the application.
- One person's data on request: there is no export or erasure tool.
- Backups. Local copies go after 14 days (`KEEP_DAYS`); **copies on the remote are never removed by these scripts**: set
  an expiry rule at the provider. Until a backup expires, what retention deleted can still be restored from it.
- Logs: capped at 50 MB a service, so how far back they reach depends on traffic.

## Redaction

Salary values and phone numbers are replaced in the audit log and in ERP form records (`app/policy/redact.py`).
Chat messages, run events, checkpoints and what is sent to the model are **not** redacted.

## Public demo

Every night the demo is reset to its seed data, whatever the periods say. Its backups still hold visitors' uploads and
chats until they expire.
