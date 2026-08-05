# Collaboration configuration architecture

Status: Proposed  
Date: 2026-08-04  
Owner: collaboration harness maintainers

## Decision

Give the bundle one operator-owned configuration surface, and put three consumers behind it: a
declared billing mode, a session context-cost governor, and role-based cross-talk routing. Add one
editor, `/configure`, that validates and writes that surface. No skill reads raw model names,
dollar limits, or provider binaries directly again.

Billing mode is declared per provider, never inferred. Under API billing, cost controls are
denominated in dollars and enforced. Under a subscription plan, dollars are notional and cannot
block anything; the enforceable unit becomes tokens and calls inside the plan's reset window.

The session governor measures tokens and cache rebuilds, which are billing-mode independent. It
recommends a handoff; it never terminates a session or edits a prompt. The operator remains the
gate, as they are for commit, push, and merge.

## Incident

A single Claude Code session on this repository cost **$15.37** on `claude-opus-5`. Its reported
usage was 1.2k input, 54.4k output, 12.6M cache read, and 1.2M cache write, over 13m 55s of API
time and 1d 0h 18m of wall time.

At Opus 5 rates — $5.00/MTok input, $25.00/MTok output, $0.50/MTok cache read (0.1x), $6.25/MTok
cache write (1.25x at the default five-minute TTL) — that itemizes as:

| Line | Tokens | Cost | Share |
| --- | ---: | ---: | ---: |
| Cache write | 1.2M | $7.50 | 49% |
| Cache read | 12.6M | $6.30 | 41% |
| Output | 54.4k | $1.36 | 9% |
| Input | 1.2k | $0.01 | 0% |
| Computed total | | $15.17 | |

The computed total lands within $0.20 of the reported figure, so the model of the spend holds.

Three facts follow from it, and they set the whole design:

- **The cache was not the problem; it was the saving.** Those 13.8M tokens at full input price
  would have cost about $69. The cache reduced that to $13.80.
- **The waste was rebuilds, not reads.** 1.2M write tokens against 12.6M read tokens means the
  cached prefix was rebuilt from cold roughly a dozen times. The prompt cache TTL refreshes on
  use, so a continuous session holds one entry indefinitely at read price. This session was idle
  for more than 99% of its wall time, and every return after five minutes paid a full rebuild at
  1.25x.
- **Cost scales with the square of session length.** The API is stateless: every request re-sends
  the whole conversation, and the cached prefix is billed at read rate on every turn. Cumulative
  read tokens are therefore roughly `turns × context`, and context itself grows with turns, so the
  total approximates `s·N²/2`. Doubling a session's length roughly quadruples its read cost. A
  larger observed session on the same repository reached **about $600 with roughly 720M cache-read
  tokens** — 720M at $0.50/MTok is about $360 of reads alone, with the balance in rebuilds and
  output. Nothing anomalous happened; that is the arithmetic of a long session with a large
  context. The number surprises because the re-sent context is never visible in the transcript.
  This is the single strongest argument for handing off early rather than late: the saving from
  ending a session is superlinear in how long it has already run.
- **Only two levers exist on this surface.** Compressing the same work into one sitting would have
  paid roughly one rebuild instead of twelve. Shrinking the carried context reduces rebuilds and
  reads together, because reads scale as requests times context size. Keepalive heartbeats and the
  one-hour TTL are real levers but not available here: Claude Code owns its own `cache_control`
  placement and TTL, and exposes neither. Heartbeating also only beats rebuilding for gaps under
  about 56 minutes, which does not cover the observed gap profile.

The second incident is quieter and has no dollar figure. The optional review runtime records
`total_cost_usd` from the reviewer CLI's JSON envelope into `ai-reviews/spend/ledger.jsonl` and
enforces `AI_REVIEW_ROLLING_SPEND_LIMIT_USD` against the sum. Under a subscription plan that
figure is notional: the operator spent nothing, and the gate still refuses to run once the
phantom total crosses the limit. A review gate that disables itself over money that was never at
risk is worse than one with no limit, because the failure is silent and reads as policy.

The bundle already recognizes this distinction in one place. The Codex subagent routing
architecture lists as a non-goal: *infer subscription quota usage from API token prices*. The
principle is written down and implemented nowhere.

## Goals

The configuration surface must:

1. declare billing mode per provider, and refuse to guess it;
2. keep every dollar-denominated control inert under a plan, while still recording notional cost
   as evidence;
3. measure session cost in units that hold under either billing mode;
4. detect that a session has both grown expensive and drifted off its original task, and
   recommend a handoff before the next expensive turn;
5. write that handoff into the artifact the delegation flow already validates, so a
   cost-driven handoff and a delegation handoff are interchangeable;
6. resolve a work role to a provider and profile without any skill naming a model;
7. let repository policy tighten a limit and never loosen one;
8. keep the operator as the decision owner for ending or continuing a session;
9. expose one editor and one validator, so a misconfiguration is a startup error rather than a
   surprise at spend time; and
10. add no per-turn model call, because a detector that spends tokens to save tokens is not a
    saving.

## Non-goals

This decision does not:

- change Claude Code's cache placement or TTL, which the bundle does not control;
- promise a cross-provider measure of actual spend when a CLI reports none;
- treat notional plan pricing as a shadow price for quota;
- terminate, compact, or rewrite an active session automatically;
- move model or effort selection out of operator-owned configuration;
- add a hosted service, daemon, or telemetry sink;
- replace the rolling spend ledger, whose reserve-before-launch and settle semantics stay as they
  are; or
- make the session governor a prerequisite for any existing skill.

## Module boundary

`collab_config` is the deep module. Its interface accepts a lookup and returns a resolved,
validated value with its provenance. Callers see one answer and never merge files themselves.

```text
/configure ─────────┐
                    ├─> collab_config ─> resolved value + provenance
session governor ───┤        │
role resolver ──────┤        ├─> user preferences  (~/.config/codex-claude-skills/preferences.json)
review_gate ────────┘        ├─> repository policy (.codex-claude-skills.json)
                             └─> explicit flags
```

The module hides precedence, schema versioning, billing-mode semantics, unit conversion, and the
narrow-only rule. `doctor.sh` calls the same validator the editor uses, so a configuration that
passes the doctor cannot fail at spend time for a schema reason.

Three consumers sit above it and share nothing else:

- **session governor** — reads a session transcript, computes cost and drift signals, emits a
  recommendation;
- **role resolver** — maps a work role to a provider, model, effort, and sandbox mode;
- **review_gate** — keeps its existing shell profile, and gains one key for billing mode.

## Configuration schema

The user file already exists at `~/.config/codex-claude-skills/preferences.json` and is read today
only by the two `deliberate-with-peer` runners through `scripts/read-preference.py`. Version 2
extends it rather than adding a second file. An unversioned file is version 1 and keeps its
current four-key meaning, with a deprecation warning — the same compatibility posture the review
profile takes.

```json
{
  "version": 2,
  "providers": {
    "claude": {
      "kind": "claude-code",
      "billing": "plan",
      "windowHours": 5,
      "model": "claude-fable-5",
      "effort": "xhigh"
    },
    "codex": {
      "kind": "codex-cli",
      "billing": "api",
      "model": "gpt-5.6-sol",
      "effort": "high"
    }
  },
  "roles": {
    "peer":                { "provider": "codex" },
    "adversarial-review":  { "provider": "codex", "sandbox": "read-only" },
    "implementer":         { "provider": "codex", "sandbox": "workspace-write" },
    "frontend-implement":  { "provider": "claude", "mode": "subprocess" },
    "design-engineer":     { "provider": "claude", "mode": "in-session" }
  },
  "skills": {
    "codex-implementation":        { "model": "gpt-5.6-terra", "effort": "medium" },
    "ui-nitpicker":                { "model": "claude-fable-5" },
    "delegate-frontend-to-claude": { "model": "claude-fable-5" }
  },
  "session": {
    "maxCacheRebuilds": 8,
    "maxContextTokens": 120000,
    "maxCostUsd": 8.00,
    "driftThreshold": 0.6,
    "minTurnsBeforeDrift": 6,
    "action": "warn"
  },
  "deliberation": {
    "maxRounds": 2,
    "sessionPolicy": "resume-within-task",
    "architectureAuthor": "codex",
    "architectureReviewer": "claude"
  },
  "peerAudit": { "policy": "offer" }
}
```

`providers` is the new nesting. The version 1 `claude.*` and `codex.*` blocks migrate into it
unchanged, which keeps the existing rule intact: those fields configure the **peer** call only —
`codex.*` when Claude initiates, `claude.*` when Codex initiates. The initiating session always
runs at whatever model its own CLI is set to.

The review profile gains one key, because it is sourced Bash and cannot read JSON:

```bash
AI_REVIEW_BILLING_MODE=api|plan|unknown
```

### Precedence

Two classes of setting, with opposite winners. Collapsing them into one rule is what makes a
single precedence order wrong.

| Class | Examples | Order (first wins) |
| --- | --- | --- |
| Spend-authorizing | `billing`, `maxCostUsd`, `provider`, `model` | explicit flag → user → repository (narrow only) → default |
| Process policy | `peerAudit.policy`, `driftThreshold`, required roles | explicit flag → repository → user → default |

A repository may lower a budget, restrict which providers a role may use, or tighten a drift
threshold. It may not raise a budget, redirect a role to a more expensive provider, or change a
declared billing mode. A repository-side attempt to loosen a spend control is a validation error
naming the key and both values, not a silent clamp — the operator learns that the repository tried.

The reasoning matches the module's existing trust boundary. `.review-hooks.conf` is trusted
repository policy that the operator reviews as executable code, and it is allowed to make the gate
stricter. Nothing checked into a repository should be able to authorize spending against a personal
account.

## Billing mode

`credential_scope` already answers *whose account pays*. `billing` answers *what the unit is*. The
axes are independent: personal with an API key is personal dollars; personal on a Max plan is
personal quota.

| Concern | `api` | `plan` |
| --- | --- | --- |
| Ledger unit | USD, enforced | tokens and calls inside `windowHours`; USD written as `notional_usd` |
| `AI_REVIEW_MAX_BUDGET_USD` | hard per-run cap | retained as a runaway guard; not ledgered as spend |
| Rolling limit | dollars in the window | calls or tokens in the reset window |
| `--max-budget-usd` on launch | passed | passed (bounds one runaway run; the figure is notional) |
| Refusal reason code | `spend_limit` | `quota_window` |
| Governor threshold | `maxCostUsd` and token counts | token counts only |
| Governor display | dollars charged | rebuilds and tokens, **plus the API-equivalent figure** |

Under a plan the API-equivalent figure is still **shown**, because it is the only intuitive scale
for how much work a session has consumed — an operator reads "$47 equivalent" faster than
"94M cache-read tokens". It is displayed labelled as an equivalent, never as an amount charged,
and it is inert: it sets no threshold, blocks no run, and appears in evidence as `notional_usd`
rather than `actual_usd`. A plan-mode configuration that supplies `maxCostUsd` is a validation
error naming the key, not a silently ignored value — an operator who set a dollar cap under a plan
believes they have a cap.

`unknown` is the default and **fails closed on the paid path**: a run that would consume a model
call refuses until the mode is declared. This is the posture the gate already takes for the
reviewer model, which is required before a paid attempt so that a run never inherits an
interactive CLI default, and for personal quota, which needs a per-invocation opt-in.

Mode is detectable heuristically — a present `ANTHROPIC_API_KEY` suggests API billing, an
OAuth session with no key suggests a plan — and the heuristic is reported, never applied. Guessing
wrong is expensive in both directions: a phantom block under a plan, an unbounded real bill under
an API key. `doctor.sh` prints the detected mode beside the declared one and warns on mismatch or
absence.

The existing `SpendLedger` needs no new locking or settle logic. It needs its unit parameterized
and its blocking decision gated on mode.

## Session governor

### Signals

Four signals, all computed from the session transcript and a `git` call. None costs a token.

| Signal | Source | Purpose |
| --- | --- | --- |
| Cumulative cache-write tokens, as a rebuild count | per-turn `usage` | the dominant cost line |
| Context size | per-turn `usage` | the multiplier on reads and rebuilds |
| Idle gap since the previous turn | turn timestamps | predicts whether the next turn pays a rebuild |
| Path drift | file paths in tool-call arguments | whether the session is still on its original task |

Drift is the Jaccard distance between the set of paths touched in the first window of turns after
the session's start and the set touched in the most recent window: `1 - |A ∩ B| / |A ∪ B|`, five
turns per window. Drift is undefined when either set is empty, and an undefined signal never
fires.

### The compound condition

Neither signal alone is a reason to hand off. A long session on one feature is the cache working
correctly. A topic switch at turn three is cheap. The governor fires only when a session is
**both expensive and diverged**:

```text
rebuilds >= maxCacheRebuilds  OR  context >= maxContextTokens
        AND  drift >= driftThreshold
        AND  turns >= minTurnsBeforeDrift
```

Under `billing: api`, `cost >= maxCostUsd` joins the first clause. Under `plan` it is absent,
because the dollar figure is notional and would fire on spend that did not happen.

`minTurnsBeforeDrift` exists because drift is meaningless before a baseline is established; a
session's first few turns often touch unrelated files while orienting.

### Surface

A `UserPromptSubmit` hook is the right event: it runs before the turn, so the recommendation
arrives while the spend is still avoidable, and it can inject context. `PreCompact` is a secondary
trigger, because compaction firing is itself evidence the context outgrew its budget.

The hook injects a bounded reminder naming the original task, the measured signals in the unit the
billing mode calls for, and the exact command. It does not end the session, does not compact, and
does not alter the operator's prompt. `action` selects `warn`, `warn-once`, or `silent`.

Hook registration goes through the same atomic, key-preserving merge into `~/.claude/settings.json`
that `scripts/configure-claude-alert.py` already performs for the terminal-bell preference —
including its refusal to write through a symlink.

## Handoff contract

`/handoff` writes `plans/agent-handoffs/<task-slug>.md` and invents no format. That artifact
already has an enforced schema:
`.agents/skills/delegate-frontend-to-claude/scripts/run-claude-frontend.sh` validates seven
markers — `Status:`, `Next owner:`,
`## Codex queue`, `## Claude queue`, `## Codex return queue`, `## Resume instructions`, and
`### Exact next prompt` — and requires at least one open stable-id checkbox before it will launch
Claude.

Reusing it has a property worth stating plainly: a handoff produced by cost pressure is
byte-compatible with one produced by model-to-model delegation. Same validator, same resume path,
same next-owner semantics. A session that ends for cost reasons is resumable by the same runner
that resumes a delegated one.

The peer deliberation record under `plans/model-deliberations/` keeps its own five-marker schema
and is not touched.

## Role routing seam

The role vocabulary is already latent in the bundle; it is hardcoded at each call site rather than
resolved. `codex-implementation` always shells to `codex exec`; `run-claude-peer.sh` always shells
to `claude`; `ui-nitpicker` always routes its audit to `codex-review`.

| Skill | Role it needs | Today's fixed target | Configurable |
| --- | --- | --- | --- |
| `codex-implementation` | `implementer` | `codex exec -s workspace-write` | provider, model, effort, sandbox |
| `codex-review` | `adversarial-review` | `codex exec -s read-only` | provider, model, effort |
| `codex-computer-use` | `computer-use` | `codex exec` + app surface | provider, model |
| `ui-nitpicker` | `design-engineer` | in-session Claude | provider, model, mode |
| `ui-nitpicker` (audit leg) | `frontend-audit` | `codex-review` | provider, model, policy |
| `delegate-frontend-to-claude` | `frontend-implement` | `claude --print` | provider, model |
| `deliberate-with-peer` | `peer` | the other CLI | provider, model, effort, rounds |
| `route-codex-subagents` | `terra-explorer`, `terra-implementer`, `sol-reviewer` | fixed Terra/Sol table | model, effort per worker role |
| `setup-collaboration-hooks` | — | no delegation | nothing to route |

### Two-level resolution

Model cannot live only on the provider. "Opus 5 for coding, Fable 5 for the frontend" is two
models on the *same* provider, so the provider entry supplies a default and each skill entry may
override it:

```json
{
  "providers": {
    "claude": { "kind": "claude-code", "billing": "plan", "model": "claude-opus-5" },
    "codex":  { "kind": "codex-cli",   "billing": "api",  "model": "gpt-5.6-sol" }
  },
  "skills": {
    "codex-implementation":        { "provider": "codex",  "model": "gpt-5.6-terra",
                                     "effort": "medium", "sandbox": "workspace-write" },
    "codex-review":                { "provider": "codex",  "sandbox": "read-only" },
    "ui-nitpicker":                { "provider": "claude", "model": "claude-fable-5",
                                     "mode": "in-session",
                                     "audit": { "provider": "codex", "policy": "offer" } },
    "delegate-frontend-to-claude": { "provider": "claude", "model": "claude-fable-5" },
    "deliberate-with-peer":        { "provider": "codex", "effort": "high" }
  }
}
```

`codex-review` inherits `gpt-5.6-sol` from the provider; `ui-nitpicker` and
`delegate-frontend-to-claude` both use Claude but pin `claude-fable-5` for frontend work while
coding stays on `claude-opus-5`. An unset field walks up: skill entry → provider entry →
environment default. Nothing is invented; a value absent at every level means the CLI's own
default, which is the current behavior.

Resolution keys on **skill name**, not on the role, because the skill name is what an operator
reads and invokes. Roles exist underneath so that skills sharing a role inherit one sensible
default, and a `roles` block may set that default for several skills at once. A skill entry always
wins over a role entry.

### The skill names will lie

`codex-implementation` routed to Claude is a skill whose name asserts a provider it no longer uses.
This is the same failure as a prompt that opens "You are Codex…", one level up, and it is not
cosmetic: an operator reading `/configure` output sees a contradiction and cannot tell which half
is authoritative.

Two mitigations, and the choice belongs to the operator, not this document:

- keep the `codex-*` names as permanent aliases and introduce neutral primary names
  (`implementation`, `review`, `computer-use`), so a rerouted skill is still discoverable under the
  name someone learned first; or
- refuse a cross-provider override on a provider-named skill, and require the neutral alias to
  express it — which keeps every name truthful at the cost of one extra concept.

`/configure` must surface whichever rule is active at the moment of the override, rather than
accepting it silently and leaving the name to be discovered later.

`route-codex-subagents` is the one entry whose model table currently lives outside this bundle
entirely — in Codex custom-agent profiles or `.codex/config.toml`. Surfacing its
`terra-explorer` / `terra-implementer` / `sol-reviewer` designations here does not move ownership
of those profiles; it makes the requested role and its expected model visible in one place, which
is what the routing architecture already asks for when it says skills should request a role and
remain independent of model pricing.

Four constraints the resolver owns, each of which is a way this seam fails if left implicit:

1. **Self-routing loses the property that motivated the role.** Routing `adversarial-review` to
   Claude from inside Claude Code either spawns a nested `claude --print`, paying twice for one
   opinion, or answers in-session and forfeits independence. `mode` is therefore explicit
   (`in-session` or `subprocess`), and a resolution that makes a reviewer share the initiator's
   model and session warns.
2. **Capability is not uniform.** Codex has sandbox modes; Claude has permission modes; computer
   use exists only on some surfaces. A role declares the capability it needs and the resolver
   rejects a provider that lacks it, rather than emitting a flag the CLI will refuse.
3. **Prompts name their peer.** Templates open with "You are Codex…". A reprovisioned role makes
   that sentence false. Prompt text becomes parameterized by peer name and kind, or drops the
   persona framing for role framing.
4. **Session semantics differ.** Codex resumes by a thread id scraped from a `thread.started`
   event; Claude resumes by a client-generated UUID passed to `--session-id`. The two peer runners
   already encode this asymmetry separately. Unifying it behind one adapter is the largest single
   cost in this decision, and it is the reason routing is staged last.

Once `billing` is per-provider, the resolver can express a decision the bundle currently cannot:
sending a role to the API-billed provider while the plan-billed one is near its window limit.

## Failure and fallback

- **Billing mode undeclared** — refuse the paid path with `billing_undeclared`; report the
  detected heuristic and the exact key to set. Free paths are unaffected.
- **Transcript unreadable or malformed** — the governor emits nothing. A cost detector must never
  block work over its own input.
- **Drift undefined** (no file-touching tools yet) — no recommendation; cost thresholds still
  apply.
- **Repository tries to loosen a spend control** — validation error naming the key, the user
  value, and the repository value. Not a silent clamp.
- **Config invalid** — `/configure --validate` and `doctor.sh` fail with the offending path.
  Consumers fall back to documented defaults for policy settings, and refuse for
  spend-authorizing ones.
- **Role resolves to an unavailable provider** — report the capacity blocker and keep the work
  local. Never silently substitute a different provider, matching the routing policy's existing
  rule against silent Sol fallback.
- **Hook registration would overwrite a foreign key** — merge and preserve, as the alert
  configurator already does; refuse on a symlinked settings file.

## Rejected designs

### Keepalive heartbeats as the primary mechanism

Reading a cache entry refreshes its TTL, so a request every four and a half minutes holds the
prefix open at read price. Bridging a gap of length *T* costs `ceil(T / 4.5min)` reads at 0.1x
against one rebuild at 1.25x, so heartbeating wins only below roughly 56 minutes. The observed
session was idle for over 24 hours across few sittings, which is the wrong side of that line.
Claude Code also exposes no cache control, so the lever is unavailable on the surface where the
cost occurred. It remains valid for API code the bundle writes.

### A one-hour TTL as the fix

Doubles the write multiplier to buy twelve times the survival window, and is the right call for
bursty work with sub-hour gaps. Same availability problem: not settable from Claude Code.

### Model-based drift detection

Asking a model whether the topic changed is more accurate than a path-set heuristic and costs
tokens and latency on every prompt. A governor whose purpose is reducing token spend cannot bill
per turn to do it. The heuristic is cheap, deterministic, and testable; when it is wrong the cost
is one ignorable reminder.

### Automatic session termination or compaction

Ending a session on a threshold destroys work in progress and takes a judgment the operator owns.
The bundle keeps the operator as the commit, push, and merge gate; session lifetime belongs in the
same category. The governor recommends and records.

### One global billing mode

An operator can hold a Claude subscription and pay API rates for Codex, or the reverse. A single
mode misprices one of them, and the mispriced side is the one that silently blocks.

### Dollar budgets with a plan multiplier

Converting notional plan pricing into an effective dollar figure keeps one code path, and encodes
exactly the inference the routing architecture already rejected as a non-goal. Quota windows and
token prices are not proportional, and the multiplier would need per-plan maintenance.

### A separate config file per feature

Three files means three precedence rules, three validators, three doctor checks, and three ways to
disagree about which provider is in use. One file with a version field costs one migration.

## Acceptance rules

The architecture is satisfied only when tests prove:

- an unversioned preferences file keeps its version 1 meaning and warns;
- a version 2 file resolves provider, role, and session values with correct precedence per class;
- a repository policy that lowers a budget applies, and one that raises a budget fails with both
  values named;
- a paid path refuses when billing mode is `unknown`;
- under `billing: plan`, reported cost is recorded as `notional_usd`, is displayed labelled as an
  equivalent, sets no threshold, the rolling limit does not block, and a refusal that would have
  been `spend_limit` is `quota_window`;
- a plan-mode configuration supplying `maxCostUsd` fails validation rather than ignoring it;
- under `billing: api`, existing spend-ledger behavior is byte-for-byte unchanged;
- the governor fires only when a cost signal and the drift signal both cross, and never before
  `minTurnsBeforeDrift`;
- the governor emits nothing on an unreadable transcript and nothing when drift is undefined;
- the governor makes no model call on any path;
- a long single-task session with a large context does not fire;
- `/handoff` output passes the seven-marker validation in
  `run-claude-frontend.sh` and contains at least one open stable-id task;
- hook registration preserves unrelated keys in `~/.claude/settings.json` and refuses a symlink;
- two skills on the same provider resolve to different models when each pins its own, and both
  inherit the provider default when neither does;
- a skill entry overrides a role entry, and an unset field walks skill → provider → environment
  default without inventing a model;
- a cross-provider override on a provider-named skill surfaces the active naming rule rather than
  applying silently;
- a role resolving to the initiator's own model and session emits the self-routing warning;
- a role requiring a capability its provider lacks is refused, not launched;
- an unavailable provider produces a capacity blocker rather than a substitution;
- `doctor.sh` reports declared and detected billing mode and warns on mismatch; and
- `doctor.sh --strict` fails on an invalid configuration.
