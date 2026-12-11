# AI agent rollout roadmap for a construction company

A one-page plan for taking internal AI agents from a demo like this one to daily use in a mid-sized construction
company with head-office departments (HR, finance, procurement, QA/QC, legal) and project site teams.

## Discovery (weeks 1–4)

1. **Interviews.** Spend 45 minutes with 2–3 people per department and per site role (site engineer, QA/QC,
   quantity surveyor, site secretary, HR, procurement). Ask about their week: which tasks repeat, where they copy
   data between systems, and where they search for documents.
2. **Task inventory.** Make one row per task with the department, frequency, time per occurrence, systems and
   documents involved, and who approves the result.
3. **Scoring.** Score each task: **frequency × time saved × (1 / risk) × data readiness**, each on a 1–5 scale.
   Risk covers the cost of a wrong answer, and whether the task is a write action or touches personal or financial
   data. Data readiness asks whether the documents are digital, current, owned and access-controlled.
4. **Pick 3–5 pilots** with a high score, an engaged department head and a measurable baseline (minutes per task,
   error or rework rate). Agree on success metrics before building.

## Phase 1 (0–3 months): knowledge assistant and governance baseline

- **Knowledge assistant** over technical documents (specifications, method statements, standards) and HR policies.
  It uses hybrid search with OCR for scanned files, page-level citations and ACLs from the existing file shares or
  DMS groups.
- **Acceptance-record extraction**: turn scanned *biên bản nghiệm thu* into structured records, with a human review
  of low-confidence fields, feeding the project register.
- **Microsoft Teams integration** (bot plus a message extension) so site staff can use it from their phones without
  a new app.
- **Governance baseline**: SSO, roles mapped from directory groups, an audit log with PII redaction, department token
  budgets, prompt-injection fencing, a data-processing review with legal and IT, and an AI usage policy.
- **Metrics**: weekly active users per department; answer acceptance (👍 rate ≥ 80%); citation coverage ≥ 95% of
  document answers; extraction field accuracy ≥ 95% after review; minutes saved per record.

## Phase 2 (3–6 months): agents that act, with approvals

- **Browser assistant for ERP data entry** (timesheets, material requisitions, progress updates). It drafts entries
  from chat or documents and submits only after the user approves the exact values. Each run is recorded.
- **Contract comparison**: diff a subcontract against the template and flag deviating clauses, payment terms and
  penalties for legal review.
- **Meeting minutes** from site and coordination meetings, with action items assigned to people and RFIs.
- **Skill library rollout per department**: reflection drafts reusable procedures, department champions review them,
  and approved skills are shared across sites. Track steps per task with and without a skill.
- **Metrics**: hours saved per month per process; ERP entry error rate; approval rate (and rejection reasons);
  steps and cost per task trending down; zero unapproved writes.

## Phase 3 (6–12 months): cross-system agents and continuous quality

- **Cross-system agents** that span document management, ERP, HR and scheduling, for example "prepare the monthly
  progress report for project A" or "check that the materials for next week's pour are ordered and inspected".
- **KPI dashboards** for management: adoption, time saved, cost per department, quality incidents and open approvals.
- **Continuous evals**: golden sets per department in CI, sampled production traces graded weekly, and regression
  gates on model, prompt or skill changes.
- **Metrics**: cost per successful task; eval pass rate ≥ 95% before every release; incidents per 1,000 runs; share
  of processes with an owner and a skill library.

## Risks and controls

| Risk | Controls |
|---|---|
| **Data access**: users see documents or salaries they should not | ACL filtering in the retrieval query; policy checked in the agent and again in each tool; least-privilege service tokens; quarterly access review; redacted audit |
| **Hallucination**: wrong spec value or policy | Citations required and verified; "not found" over guessing; write actions only after approval of the exact arguments; evals on known questions; feedback loop to experiences |
| **Cost** | Monthly token budget per department with blocking; a light model for extraction and reflection; caching; cost per task on the dashboard |
| **Prompt injection** via documents or emails | Fence untrusted text; tools scoped by role; no autonomous external actions; injection cases in the eval set |
| **Change management**: low adoption, distrust | Department champions, short role-specific training, quick wins first, visible "time saved" numbers, an easy 👎 with a comment that leads to fixes |

## Team and process

- **Core team**: product owner (business side), 2 agent engineers, 1 data/integration engineer, part-time security
  and legal reviewers. Each department names one **champion** who owns its skills, eval cases and feedback triage.
- **Prompt and template library**: versioned system prompts, tool descriptions and skill templates in the repo,
  changed through review and gated by evals.
- **Cadence**: a two-week release train; monthly steering with department heads on metrics and the next pilots;
  a quarterly policy and access review.
- **Training**: a 30-minute onboarding per role (what the assistant can and cannot do, how approvals work, how to give
  feedback), plus a prompt cookbook with examples from each department.
