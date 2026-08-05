# Collaboration review hooks

This optional module provides two Git hook adapters backed by one versioned profile:

```text
pre-commit → deterministic staged-change checks
pre-push   → configurable commands → verify one cached review decision
```

The hooks are thin adapters. Every review decision lives in the `review_gate` Python module
behind one executable, `.review-hooks/bin/review-gate`. It owns target resolution, policy
validation, prompt construction, process supervision, result parsing, evidence, caching, and
acknowledgements.

Installing the skills does not activate these hooks. Activation requires a separate, explicit
`review-hooks/install.sh` invocation.

The implementation requires Bash 4 or newer and, for AI review, Python 3 and `sha256sum`; these
are common on GNU/Linux but may need installation on other platforms.

## Install

From the bundle root:

```bash
review-hooks/install.sh \
  --repo /path/to/repository \
  --profile generic
```

The installer copies runtime files into `.review-hooks/`, hook adapters into
`.collaboration-hooks/`, and the selected profile into `.review-hooks.conf`. It then sets the local
repository's `core.hooksPath` to `.collaboration-hooks`.

Use `--dry-run` to inspect the decision first. Use `--force` only to update an installation whose
existing files you have reviewed.

## Existing hook systems

Git supports one `core.hooksPath`. The installer therefore refuses to replace Husky, Lefthook, a
committed `.githooks` directory, or any other configured hook path by default.

Choose one of these approaches:

1. Install without activation:

   ```bash
   review-hooks/install.sh \
     --repo /path/to/repository \
     --profile generic \
     --no-activate
   ```

   Then invoke the relevant deep implementation from the existing hook:

   ```bash
   .review-hooks/scripts/check-staged-change.sh
   .review-hooks/scripts/check-commit-message.sh "$1"   # from a commit-msg hook
   .review-hooks/scripts/run-pre-push-gate.sh
   ```

2. Explicitly replace the current hook path:

   ```bash
   review-hooks/install.sh \
     --repo /path/to/repository \
     --profile generic \
     --replace-hooks-path
   ```

   The installer records the previous path and restores it on deactivation.

Never chain two tools that each expect to consume pre-push standard input without explicitly
capturing and replaying that input.

## Profile interface

`.review-hooks.conf` is trusted repository policy sourced by Bash. Review changes to it as
executable code.

Required version:

```bash
REVIEW_HOOKS_PROFILE_VERSION=2
```

Deterministic controls:

```bash
PRE_COMMIT_SECRET_SCAN=1
PRE_COMMIT_COMMANDS=''
COMMIT_MSG_COMMANDS=''
PRE_PUSH_COMMANDS=''
```

Commands are newline-separated Bash commands executed from the repository root. Pre-commit
commands receive `REVIEW_HOOKS_STAGED_FILES_FILE`, a temporary newline-delimited list of staged
paths. Commit-msg commands receive `REVIEW_HOOKS_COMMIT_MSG_FILE`, the absolute path of the
commit-message file; an empty `COMMIT_MSG_COMMANDS` makes the hook a no-op. A command's exit code
blocks the commit, so a warn-only checker must exit zero itself or carry a trailing `|| true`.
Pre-push commands receive `REVIEW_HOOKS_PUSH_UPDATES_FILE`, which contains Git's pre-push
standard-input records.

AI-review controls (version 2):

```bash
AI_REVIEW_ENABLED=0
AI_REVIEW_PRODUCT_NAME='this repository'
AI_REVIEW_DEFAULT_BASE='origin/main'
AI_REVIEW_BACKEND_PATH_REGEX='^(api/|backend/|server/|db/|migrations/|sql/)'
AI_REVIEW_SENSITIVE_PATH_REGEX='...'
AI_REVIEW_SENSITIVE_PATH_ALLOW_REGEX='\.example$'
AI_REVIEW_PUSH_MODE=verify
AI_REVIEW_TOTAL_TIMEOUT=600
AI_REVIEW_KILL_GRACE=5
AI_REVIEW_MAX_ATTEMPTS=1
AI_REVIEW_RETRYABLE_FAILURES=''
AI_REVIEW_MIN_RETRY_TIME=30
AI_REVIEW_MAX_DIFF_LINES=3000
AI_REVIEW_MAX_BACKEND_DIFF_LINES=1200
AI_REVIEW_MAX_PROMPT_TOKENS=32000
AI_REVIEW_MAX_PRIOR_REPORT_BYTES=12000
AI_REVIEW_MAX_OUTPUT_BYTES=30000
AI_REVIEW_MAX_BUDGET_USD=2.00
AI_REVIEW_MODEL='claude-sonnet-5'
AI_REVIEW_BILLING_MODE=unknown
AI_REVIEW_ROLLING_SPEND_LIMIT_USD=10.00
AI_REVIEW_ROLLING_SPEND_WINDOW_HOURS=24
AI_REVIEW_ROLLING_CALL_LIMIT=0
```

`AI_REVIEW_TOTAL_TIMEOUT` covers the whole run: prompt creation, every attempt, parsing, and
cleanup. `AI_REVIEW_MAX_BUDGET_USD` is also run-wide; attempt caps sum to it. `AI_REVIEW_MODEL`
is required before a paid attempt starts — a run never inherits the operator's interactive CLI
default. The rolling limit bounds paid spend across runs inside the window; set `0` to disable.

### Billing mode

`AI_REVIEW_CREDENTIAL_SCOPE` answers *whose account pays*. `AI_REVIEW_BILLING_MODE` answers *what
the unit is*, and the two are independent: personal with an API key is personal dollars, personal
on a subscription is personal quota.

| Concern | `api` | `plan` |
| --- | --- | --- |
| Ledger amount column | `actual_usd` — money that left the account | `notional_usd` — an API-equivalent figure, shown for scale |
| Enforceable window limit | `AI_REVIEW_ROLLING_SPEND_LIMIT_USD` | `AI_REVIEW_ROLLING_CALL_LIMIT` |
| The other limit | `AI_REVIEW_ROLLING_CALL_LIMIT` must be `0` | `AI_REVIEW_ROLLING_SPEND_LIMIT_USD` must be `0` |
| `AI_REVIEW_MAX_BUDGET_USD` | hard per-run cap | retained as a runaway guard; the figure is notional |
| Refusal reason code | `spend_limit` | `quota_window` |

Setting the limit that the declared mode cannot enforce is a validation error naming both keys, not
a silently ignored value — an operator who set a cap believes they have one. Under a plan the
dollar figure is still recorded, because "$47 equivalent" reads faster than "94M cache-read
tokens", but it is inert: it sets no threshold and blocks no run, and it appears in evidence as
`notional_usd` so that no reader mistakes it for an amount charged.

`unknown` is the default and **fails closed on the paid path**: any run that would consume a model
call refuses until the mode is declared, exactly as an unnamed `AI_REVIEW_MODEL` and un-opted
personal quota already do. The mode is never inferred. A present `ANTHROPIC_API_KEY` suggests API
billing and an OAuth session suggests a plan, but guessing wrong is expensive in both directions —
a phantom block under a plan, an unbounded real bill under an API key.

The generic profile keeps AI review disabled. Enable it only after adapting repository naming, path
classification, sensitive-path rules, budgets, credential ownership, and billing mode.

### Upgrading an existing install

`AI_REVIEW_BILLING_MODE` defaults to `unknown`, and `unknown` refuses on the paid path. An existing
profile that omits the key keeps every deterministic hook working, and its AI review begins
refusing with reason code `billing_mode_undeclared` until a mode is declared. This is deliberate:
the mode decides which limit is enforceable, so running without it means running with no
enforceable limit at all. Add one line to `.review-hooks.conf`:

```bash
AI_REVIEW_BILLING_MODE=api   # or: plan
```

Version 1 profiles are subject to the same requirement.

### Migrating from version 1

Version 1 profiles still load for one release, with a warning. Two meanings changed:

- `AI_REVIEW_TIMEOUT` applied to each attempt; it now maps to the run-wide deadline.
- The runner retried every non-zero exit; now only failures listed in
  `AI_REVIEW_RETRYABLE_FAILURES` retry (`startup_transport`, matched against
  `AI_REVIEW_STARTUP_EXIT_CODES`), and never after a timeout, output flood, or invalid result.

`scripts/run-ai-review-gate.sh` remains as a forwarding compatibility adapter. Move to a version
2 profile and call `bin/review-gate` directly; `doctor.sh --strict` fails on version 1.

`profiles/lmm.example.conf` is a reference adapter for Sokko/Lipa Mdogo Mdogo. It is intentionally
not a portable default.

## Manual page-review gates

Repositories can put a page-ledger checker in `PRE_PUSH_COMMANDS`. The LMM reference profile runs
`pnpm audit:pages`, which detects ledger errors and stale approvals before AI review.

Keep the operator-only action outside this module:

- Agents may run the advisory checker.
- Agents may demote a stale approval with the repository-prescribed command and a specific reason.
- Agents may register a new route as `PENDING` and add it to the manual walkthrough.
- Agents must report every `PENDING` or `REOPENED` route still awaiting review.
- Agents and automated hooks must never invoke the page-approval command.

Approval is evidence that a person physically inspected the rendered page. Automating it would
erase the meaning of the release gate. Production deployment should enforce the repository's
blocking page-audit mode separately.

## Review workflow

Run the paid review before pushing, while no remote connection is open:

```bash
AI_REVIEW_ALLOW_PERSONAL_QUOTA=1 .review-hooks/bin/review-gate review
```

Pass the opt-in per invocation, as above. Do not export it from a shell profile: an exported
value authorizes every later paid run in that shell. The rolling spend ledger bounds the damage
of a standing opt-in; it does not remove it.

`review` resolves one exact base/tree pair (upstream by default; `--base`/`--head` to pin it),
runs the bounded review, writes evidence, and caches the decision. The pre-push hook then runs
`review-gate check-push` in `verify` mode: it accepts only a matching completed decision and
never starts a reviewer while `git push` holds a connection. A network retry of the push can
never buy a second review.

CI that owns credentials and budget may set `AI_REVIEW_PUSH_MODE=run-if-missing` with
`AI_REVIEW_CREDENTIAL_SCOPE=ci` to run a missing review inside the gate.

When enabled, the gate:

- reviews one pushed branch at a time;
- reviews the aggregate remote-to-local diff rather than every commit;
- separates backend-owner paths from the general scope;
- refuses configured sensitive paths;
- runs the reviewer in its own process group and reaps the whole group on every exit path;
- bounds the run with one deadline and one spend cap, plus a rolling cross-run spend ledger;
- refuses implicit use of personal model quota and unnamed reviewer models;
- caches decisions by base, tree, policy hash, prompt template fingerprint, and reviewer
  identity, so editing the prompt template voids every cached verdict;
- carries structured open findings into an incremental follow-up, size-capped;
- writes `ai-reviews/runs/<run-id>/` evidence for every decision, including `INCONCLUSIVE`;
- exits 0 (accepted), 1 (blocking findings), or 2 (no trustworthy decision).

### Changes the gate refuses to review

The prompt embeds the diff inside reserved data tags and a result sentinel. A diff whose content
contains those tokens — including any change to `review_gate/prompts.py` itself — could forge the
data boundary or the verdict, so the gate fails closed instead of building the prompt. The same
applies to a diff over the configured size budgets. Review such a change with another tool
(a read-only Codex or Claude review, or a human), then use the skip flow below; the skip writes
its own evidence run.

### Acknowledging a blocking review

A blocking decision is overridden only by an acknowledgement bound to the exact report, base,
tree, risk class, and policy:

```bash
.review-hooks/bin/review-gate acknowledge \
  --report ai-reviews/runs/<run-id>/report.md \
  --reason "TICKET-123"
```

The gate prints this command with the exact report path when it blocks. A free-text environment
variable no longer overrides blocking findings; an exported variable cannot silently disable the
gate.

### Skipping a review

Skipping binds to the exact pushed commit, so a stale exported value cannot skip the next push:

```bash
SKIP_AI_REVIEW=<first 12+ characters of the pushed commit sha> \
AI_REVIEW_HUMAN_ACK="<ticket or reason>" \
git push
```

The skip writes its own evidence run.

Review reports, evidence, cache, and the spend ledger are written to `ai-reviews/`. Add that
directory to the target repository's ignore rules unless the repository deliberately versions
review evidence.

### Reclaiming the evidence store

`ai-reviews/` grows on every invocation, refusals included, and the spend ledger is re-read whole
on every reservation. Three commands inspect and reclaim it:

```bash
.review-hooks/bin/review-gate cache stats     # what the store holds
.review-hooks/bin/review-gate cache explain   # what retains each run
.review-hooks/bin/review-gate cache prune     # report; add --yes to apply
```

Reclamation is reachability-based. A run directory is retained when any entry under `cache/`,
`state/`, or `acks/` names a report inside it — those three stores re-digest their report and
discard themselves if it disappears, so deleting a referenced run makes the gate buy that review
again. `latest.md` is a rendered copy that nothing reads back, so it retains nothing.

`prune` reports and exits unless given `--yes`. If any pointer file is unreadable, reachability is
unknown and it refuses outright rather than guessing. Ledger compaction drops only entries beyond
twice `AI_REVIEW_ROLLING_SPEND_WINDOW_HOURS`, which cannot change a spend total inside the window.

## Deactivate

```bash
review-hooks/install.sh \
  --repo /path/to/repository \
  --deactivate
```

Deactivation restores the previous `core.hooksPath` when one was replaced. Installed files remain
so their removal can be reviewed and committed normally.

## Verify

```bash
bash -n review-hooks/install.sh
bash -n review-hooks/hooks/*
bash -n review-hooks/scripts/*.sh
bash -n review-hooks/bin/review-gate
review-hooks/tests/run.sh
python3 -m unittest discover -s review-hooks/tests -p 'test_*.py'
```
