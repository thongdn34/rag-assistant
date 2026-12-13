This is a reminder. It does not show that any item below was done, and nothing here is checked automatically.
This issue may be public: record results, names and findings in the company's own records, never here.

- [ ] Read the Dependabot and code-scanning alerts and the open Dependabot pull requests.
- [ ] Confirm the last scheduled CI run passed (it runs the secret scan, the dependency audit and the image scan).
- [ ] On the server, run `make review QUARTER=<quarter to review>`. Decide on every flag, then sign the file.
- [ ] A second person checks the administrator accounts listed in the review.
- [ ] Read the audit sample in the review and the trace reports in `nightly.log` since the last check.
- [ ] On a local stack, never on the server, run the injection cases on the real model:
      `make eval EVAL_ARGS="--tag injection"`. This costs money. A run on the mock model shows nothing about injection.
- [ ] Rotate the secrets that are due and remove the access of anyone who has left (`deploy/README.md`).
- [ ] Check the newest backup with `deploy/restore.sh --check`.
- [ ] Confirm in `nightly.log` that retention ran and that the periods in force are the approved ones.
      If no period is set, record that.
- [ ] Record whether the drafts in `docs/governance/` are approved yet.

The external penetration test (Gate E) is not part of this check. It stays open until someone outside the project
has done it.
