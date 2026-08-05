# Handoff: session cost governance

Status: IN_PROGRESS
Next owner: Claude (fresh session)
Branch: `feat/cache-management`
Last pushed: see `git log --oneline -1 origin/feat/cache-management`

## Why this handoff exists

The session that produced this work reached roughly 740k context and ~$130
API-equivalent. Cost grows with the square of session length, so continuing was
strictly more expensive than restarting from a record. This file is that record.

## What shipped

- `install-remote.sh` / `install-remote.ps1` — POSIX-sh and PowerShell remote
  installers, user-scope by default, never activate hooks.
- `docs/harness/collaboration-configuration-architecture.md` — the design doc
  (Status: Proposed).
- `.claude/skills/collab-config/scripts/session_governor.py` — reads a Claude
  Code transcript, reports cost and cache rebuilds, recommends a handoff when a
  session is **both** expensive and drifted. Has `--hook` mode. Always exits
  zero. Mirrored byte-identical into `.agents/skills/collab-config/scripts/`.
- `.claude/skills/collab-config/scripts/configure_session_governor.py` — guided
  menu to register the hook.

  These live inside the skill directory, not in top-level `scripts/`, because
  `install.sh` ships only `.claude/skills/*`, `.agents/skills/*`, and
  `review-hooks/`. Anything in top-level `scripts/` never reaches an installed
  user. This was caught late; verify any new executable the same way:

  ```bash
  H=$(mktemp -d)/home; mkdir -p "$H"
  HOME="$H" sh install-remote.sh --from-dir "$PWD" >/dev/null
  ls "$H/.claude/skills/collab-config/scripts/"
  ```
- `.claude/skills/collab-config` + `.agents/skills/collab-config` — one editor
  for the whole settings surface, both environments.
- `.claude/skills/session-handoff` + `.agents/skills/session-handoff`.
- `bootstrap.sh --session-governor ask|enable|skip`.
- `testPolicy` in `preferences.example.json`, `required|offer|off`.
- Test-first contract in all code-authoring skills, plus a contract test.

## Confirmed facts (do not re-derive)

- Opus 5: $5/$25 per MTok; cache read 0.1x, 5m write 1.25x, 1h write 2x.
- Claude Code writes **only** 5-minute-TTL cache entries
  (`ephemeral_1h_input_tokens` is 0 throughout), so the 1h-TTL lever is not
  available.
- Transcript: `~/.claude/projects/<sanitized-cwd>/<session-id>.jsonl`.
  `cache_read_input_tokens` is per call, not cumulative.
- Assistant records with all-zero usage are local markers, not API calls
  (observed model `<synthetic>`); excluded by token count, not by name.
- Hook stdin carries `session_id`, `tool_name`, `tool_input`, `tool_response` —
  **no transcript path**. Injection is `hookSpecificOutput.additionalContext`
  and `hookEventName` is required.
- Rebuild threshold 0.5 is derived from a bimodal distribution over 210 real
  turns (152 below 0.05, 25 at or above 0.50 clustering 0.91–0.93).
- Governor latency: 40–80ms on a 4.1MB transcript.
- Skills are invocable as `/<name>`, so slash access needs no new installer
  surface. `.claude/commands/` exists per the settings schema but its file
  format is undocumented — not used.
- Baseline test state: **7 of 41 fail**, all because this Mac has Bash 3.2 and
  `install.sh` requires Bash 4. Not caused by this work.

## Codex-side findings (new, unacted)

- `codex` is installed but not on the sandboxed PATH.
- `~/.codex/state_5.sqlite` has a `threads` table containing `tokens_used`,
  `token_budget`, `model`, `reasoning_effort`, `cwd`, `title`, and
  **`rollout_path`** — very likely the per-thread transcript file.
- So a Codex-side governor is **feasible**, but it measures something
  different: `tokens_used` is a single aggregate with no cache read/write
  breakdown, so it cannot compute rebuild economics the way the Claude side
  does. Do not claim parity.
- `~/.codex/skills/` exists and holds real skills. The bundle's README tells
  users to install to `~/.agents/skills/`. **Which one Codex actually reads is
  unverified** — resolve this before advising users.

## Codex queue

- [ ] `X-1` Confirm whether Codex reads `~/.codex/skills/` or `~/.agents/skills/`,
      then correct the README and `doctor.sh` accordingly.
- [ ] `X-2` Inspect a real `rollout_path` file to confirm whether Codex records
      per-turn token usage, and whether Codex can run a command before a turn.

## Claude queue

- [ ] `C-1` Decide the naming rule for provider-named skills that get rerouted
      (`codex-implementation` routed to Claude). Design doc documents two
      options and deliberately leaves the choice to the operator.
- [ ] `C-2` Implement the resolver that reads `preferences.json` and returns a
      resolved provider/model per skill. Nothing consumes the `skills` block yet.
- [ ] `C-3` Enforce `testPolicy` at runtime; today it is documented but no code
      reads it.
- [ ] `C-4` Add `review-gate cache stats|explain|prune`. `review_gate` still has
      no eviction: `ai-reviews/runs/` grows on every refusal and
      `spend/ledger.jsonl` is re-read whole on every reserve.
- [ ] `C-5` Add `AI_REVIEW_BILLING_MODE` to the review profile so plan-mode
      users stop being blocked by notional spend.

## Codex return queue

- [ ] `R-1` Adversarial review of `session_governor.py` — especially the drift
      heuristic and the rebuild threshold — once a Codex CLI is on PATH.

## Operator queue

- [ ] `O-1` Merge `feat/cache-management` to `main`. The README's curl URLs
      point at `main` and 404 until then.
- [ ] `O-2` Decide whether to enable the governor, and at which scope:
      `python3 scripts/configure_session_governor.py`

## Verification evidence

```
tests/run.sh              41 tests, 7 fail (Bash-3 baseline, pre-existing)
python3 -m unittest tests.test_session_governor            36 pass
python3 -m unittest tests.test_configure_session_governor  29 pass
./package.sh --check      archives match
git diff --check          clean
```

## Resume instructions

Read this file first. Do not re-read the whole repository — the confirmed-facts
section exists so a fresh session does not repeat that work. Pick one queue
item; do not attempt several. Follow the test-first contract: write the failing
test, capture the failure, then implement.

### Exact next prompt

```text
Read plans/agent-handoffs/session-cost-governance.md. Work only on C-2: build
the resolver that reads preferences.json and returns a resolved provider, model,
effort, and sandbox mode for a given skill name, walking skill -> provider ->
environment default without inventing a value. Write the failing tests first and
show me the failure before implementing. Do not touch any other queue item.
```
