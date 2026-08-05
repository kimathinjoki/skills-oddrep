# Handoff: session cost governance

Status: IN_PROGRESS
Next owner: Claude (fresh session)
Branch: `feat/cache-management`
Last pushed: see `git log --oneline -1 origin/feat/cache-management`

## Start here

### Activation prompt

Paste this into a fresh session, in either Claude Code or Codex:

```text
Read plans/agent-handoffs/session-cost-governance.md and continue that work.

Do not re-read the repository to rebuild context — the "Confirmed facts"
section exists so you do not repeat that work, and re-deriving it is what made
the previous session expensive. Start by running the checks under "Verification
evidence" so we both know the tree is green, then report the open queues and
recommend one item. Wait for me to choose. Once I choose, take exactly that one
item and follow the test-first contract: write the failing test, show me the
failure, then implement.
```

If you already know which item you want, skip the above and use
[the exact next prompt](#exact-next-prompt) at the bottom, which is scoped to a
single task.

To see what the previous session cost before deciding how much to take on:

```bash
python3 .claude/skills/collab-config/scripts/session_governor.py \
  --transcript ~/.claude/projects/<slug>/<session-id>.jsonl --billing plan
```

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
- Baseline is now **45 of 45 passing**. The previous 7 failures were Bash 3.2;
  Bash 5.3 is installed. The last two were a genuine bug (symlinked-path
  comparison) plus a flaky test: piping a runner into `grep -q` under
  `pipefail` reports 141 when grep exits first and the runner takes SIGPIPE.
  Capture output into a variable, then match.

## Codex-side findings (new, unacted)

- `codex` is installed but not on the sandboxed PATH.
- `~/.codex/state_5.sqlite` has a `threads` table containing `tokens_used`,
  `token_budget`, `model`, `reasoning_effort`, `cwd`, `title`, and
  **`rollout_path`** — very likely the per-thread transcript file.
- So a Codex-side governor is **feasible**, but it measures something
  different: `tokens_used` is a single aggregate with no cache read/write
  breakdown, so it cannot compute rebuild economics the way the Claude side
  does. Do not claim parity.
- `~/.codex/skills/` holds only `.system/` (Codex's own built-ins). Third-party
  skills live in `~/.agents/skills/`, which is what the README already says.

## Codex queue

- [x] `X-1` Resolved. `~/.codex/skills/` holds only `.system/` (Codex's own
      built-ins, marked by `.codex-system-skills.marker`); `~/.agents/skills/`
      holds third-party skills. The README's guidance is correct. Still not
      verified by running `codex` itself.
- [ ] `X-2` **Blocked, with a known unblock.** `SELECT COUNT(*) FROM threads`
      in `~/.codex/state_5.sqlite` returns 0 and no rollout `.jsonl` exists on
      disk, so there is nothing to inspect yet. Codex is installed
      (0.146.0, at `~/.codex/packages/standalone/releases/<ver>/bin/codex`) but
      has recorded no sessions.
      **Re-probed this session and still blocked:** `SELECT COUNT(*) FROM
      threads` still returns 0, no rollout `.jsonl` exists, and `codex` is
      still absent from the sandboxed PATH. The binary itself does run when
      called by absolute path (`codex-cli 0.146.0`), so the only missing
      ingredient is a recorded session, which needs the operator.
      **Unblock:** run one real Codex session, then
      `sqlite3 ~/.codex/state_5.sqlite "SELECT rollout_path FROM threads LIMIT 1;"`
      and inspect that file for per-turn token usage. Only if it records usage
      per turn — not just the aggregate `tokens_used` — can a Codex governor
      compute rebuild economics. If it records only the aggregate, say so and
      build a token-total reporter instead; do not claim parity.

## Claude queue

**Empty.** All four remaining items landed in this session.

- [x] `C-1` Done, and extended past the original scope. Primary names are now
      provider-neutral with every old name kept as a permanent alias in the same
      tree: `implementation`, `peer-review`, `computer-use`, `frontend`,
      `route-subagents`. Three decisions worth not re-deriving:
      * `peer-review`, not `review`. Claude Code already ships a `/review`
        command; shadowing it makes which one runs a harness-dependent
        accident. The operator chose this name over `adversarial-review`.
      * `route-codex-subagents` was added to the rename set even though the
        handoff did not list it. It lives only in the Codex tree, so `codex`
        said nothing its directory did not, and the operator asked for the
        Codex side to be covered too.
      * Aliases are real directories holding a delegating stub, **never
        symlinks**: `tar` preserves a symlink and `python3 -m zipfile` follows
        it, so a symlinked alias ships as a link in one archive and a full copy
        in the other. A test forbids symlinks in both skill trees.
      `DEFAULT_SKILL_ROLES` derives each alias from its primary so they cannot
      drift, and `resolve_skill` falls back to the counterpart name for
      per-skill overrides — otherwise a `preferences.json` keyed on
      `codex-review` is silently ignored the first time someone types
      `peer-review`, routing work somewhere the operator never chose.
- [x] `C-2` Done. `resolve_config.py` walks skill -> role -> provider, refuses
      to invent a value, and enforces the two precedence classes. 22 tests.
- [x] `C-3` Done. `resolve_policy()` returns `testPolicy` / `peerAudit` with
      documented defaults; `--policy` prints it for skills to consume.
- [x] `C-4` Done. `review-gate cache stats|explain|prune` in
      `review-hooks/review_gate/cacheadmin.py`. Reachability roots are exactly
      `cache/`, `state/`, and `acks/` via `report_path`, because each of those
      re-digests its report and discards itself when it disappears — so
      deleting a referenced report makes the gate re-buy that review.
      `latest.md` is a rendered copy that **no code reads back** (verified by
      grep); had it counted as a root, the newest refusal run would pin itself
      forever and prune would reclaim nothing. `prune` reports and exits unless
      given `--yes`, and refuses outright when any pointer file is unreadable.
      Ledger compaction drops only entries beyond twice the spend window and
      rewrites **in place under the same `flock` `reserve` takes** — replacing
      the inode would leave a concurrent holder locked on a file nobody reads.
      Duplicate run ids are deliberately not collapsed: that is only
      equivalent while the file stays chronological, and two lines per run is
      not the growth problem. 12 tests.
- [x] `C-5` Done, implementing the design doc rather than the narrower
      touch-point list. The doc maps the plan-mode refusal code to
      `quota_window` and denominates the plan window in "calls or tokens", but
      the handoff listed no key to make that reachable — so a literal reading
      would have shipped a reason code that can never fire.
      `AI_REVIEW_ROLLING_CALL_LIMIT` (default `0`, off) is that key, which also
      preserves the minimal behavior when unset. Under `plan` the ledger writes
      `notional_usd` under a *different key* rather than a flag beside a shared
      one, so no reader can mistake it for money charged. Setting the limit the
      declared mode cannot enforce is a validation error naming both keys.
      `unknown` is the default and fails closed on the paid path, beside the
      existing unnamed-model and personal-quota refusals — a deliberate break
      for existing installs. 16 tests.
- [x] `C-6` Done. Model rates are configurable via `modelRates`, so a new or
      repriced model needs no code change. An unpriced model now prints the
      exact JSON to add.
- [x] `C-7` Done. Fixed a real portability bug: the peer runners compared
      `$repo_root` prefixes without canonicalising, so any repository under a
      symlinked path (all of macOS `TMPDIR`) had valid deliberation files
      rejected. Both runners now use `pwd -P`, as run-claude-frontend.sh
      already did.

## Open, not yet queued

- [ ] `N-1` **Bidirectional invocation.** Provider-neutral *names* landed; who
      may *invoke* a skill did not change, and is still decided by which tree
      ships it. Only `collab-config`, `deliberate-with-peer`, and
      `session-handoff` are mirrored into both, which is why only those read
      "Either" in the README table.
      Making `implementation`, `peer-review`, or `computer-use` invocable from
      Codex is not a copy: their bodies say "delegate to the local Codex CLI",
      which is incoherent when Codex is the invoker — it would delegate to
      itself. Each needs rewriting to address "the peer provider this role
      resolves to", plus an `agents/openai.yaml`. Same in reverse for
      `frontend`. Decide whether the bundle wants true symmetry before doing
      this; it is a body rewrite, not a rename.
- [ ] `N-2` **Version bump deferred.** `review-hooks/VERSION` is still `2.1.1`
      and `RUNTIME_VERSION` still `2.1.0`, despite `C-5` being a breaking
      behavior change. Not bumped because `README.md` pins `v2.1.1` as a
      release tag in its curl example, so bumping without cutting the tag
      creates a worse inconsistency. Fold this into `O-1`.

## Codex return queue

- [ ] `R-1` Adversarial review of `session_governor.py` — especially the drift
      heuristic and the rebuild threshold — once a Codex CLI is on PATH.

## Operator queue

- [ ] `O-1` Merge `feat/cache-management` to `main`. The README's curl URLs
      point at `main` and 404 until then. Fold `N-2` in: cut the release tag
      and bump `review-hooks/VERSION` and `RUNTIME_VERSION` together, since
      `C-5` is a breaking change and `README.md` pins `v2.1.1` in its curl
      example.
      Note for the release notes: `C-5` makes existing installs refuse paid
      reviews until `AI_REVIEW_BILLING_MODE` is declared. That is intended, but
      it is the kind of change that should not arrive silently.
- [ ] `O-2` Decide whether to enable the governor, and at which scope:
      `python3 .claude/skills/collab-config/scripts/configure_session_governor.py`

## Verification evidence

```
tests/run.sh                              46 tests, all pass
review-hooks/tests/run.sh                 22 tests, all pass
python3 -m unittest tests.test_session_governor            42 pass
python3 -m unittest tests.test_configure_session_governor  29 pass
python3 -m unittest tests.test_resolve_config              22 pass
python3 -m unittest tests.test_skill_aliases                9 pass
review-hooks python suite (discover)      70 pass
./package.sh --check      archives match
git diff --check          clean
```

Run the review-hooks python suite from its own directory, not the bundle root:

```bash
cd review-hooks/tests && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s . -p 'test_*.py'
```

## Resume instructions

Read this file first. Do not re-read the whole repository — the confirmed-facts
section exists so a fresh session does not repeat that work. Pick one queue
item; do not attempt several. Follow the test-first contract: write the failing
test, capture the failure, then implement.

### Exact next prompt

The Claude queue is empty. What remains needs the operator (`O-1`, `O-2`), a
recorded Codex session (`X-2`, `R-1`), or a scope decision (`N-1`, `N-2`).

If you want the next piece of engineering work, it is `N-1`:

```text
Read plans/agent-handoffs/session-cost-governance.md. Work only on N-1: make
the routed skills invocable from either environment. This is a body rewrite,
not a rename -- `implementation`, `peer-review`, and `computer-use` currently
say "delegate to the local Codex CLI", which is incoherent when Codex is the
invoker, and `frontend` has the mirror-image problem. Rewrite each to address
whichever peer provider its role resolves to, mirror it into the other tree
with an agents/openai.yaml, and keep every existing alias resolving. Write the
failing tests first and show me the failure before implementing. Do not touch
any other queue item.
```
