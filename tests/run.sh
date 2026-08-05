#!/usr/bin/env bash

set -uo pipefail

bundle_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
test_root="$(mktemp -d)"
trap 'rm -rf "$test_root"' EXIT
failures=0
tests=0

pass() {
  tests=$((tests + 1))
  echo "ok $tests - $1"
}

fail() {
  tests=$((tests + 1))
  failures=$((failures + 1))
  echo "not ok $tests - $1" >&2
}

new_repo() {
  local name="$1"
  local repo="$test_root/$name"

  git init -q --initial-branch=main "$repo"
  git -C "$repo" config user.name "Bundle Test"
  git -C "$repo" config user.email "bundle@example.invalid"
  printf '%s\n' "fixture" > "$repo/README.md"
  git -C "$repo" add README.md
  git -C "$repo" commit -qm "Initial"
  printf '%s\n' "$repo"
}

new_deliberation() {
  local repo="$1"
  local path="$repo/plans/model-deliberations/test.md"

  mkdir -p "$(dirname "$path")"
  cat >"$path" <<'EOF'
# Model deliberation: fixture

Status: IN_PROGRESS
Next owner: Claude

## Task

Fixture task.

## Configuration

- Calls completed: 0

## Disagreement ledger

None.

## Resume

- Exact next prompt: continue
EOF
  printf '%s\n' "$path"
}

test_install_is_inactive() {
  local repo
  repo="$(new_repo inactive)"

  if "$bundle_root/install.sh" --repo "$repo" >/dev/null &&
    [ -f "$repo/.claude/skills/implementation/SKILL.md" ] &&
    [ -f "$repo/.agents/skills/frontend/SKILL.md" ] &&
    [ -f "$repo/.agents/skills/route-subagents/SKILL.md" ] &&
    [ -z "$(git -C "$repo" config --local --get core.hooksPath || true)" ]; then
    pass "install copies helpers without activating hooks"
  else
    fail "install copies helpers without activating hooks"
  fi
}

# The remote installer runs from `curl | sh` before anything is known about the
# host shell, so every test below drives it through `sh` and `--from-dir`. No
# test may reach the network.
test_remote_installer_is_posix_and_offline_testable() {
  local script="$bundle_root/install-remote.sh"
  local checked_with="sh"

  if command -v dash >/dev/null 2>&1; then
    checked_with="dash"
  fi

  # dash -n is the real POSIX parse check. The grep only catches bashisms dash
  # tolerates. BASH_VERSINFO is deliberately not forbidden: it appears solely
  # inside single-quoted `bash -c` payloads used to probe a candidate Bash.
  if [ -x "$script" ] &&
    sh -n "$script" &&
    "$checked_with" -n "$script" &&
    ! grep -qE '\[\[|^[[:space:]]*local |declare -|mapfile|readarray' "$script" &&
    "$script" --help | grep -Fq -- "--from-dir"; then
    pass "remote installer is POSIX sh and exposes an offline source"
  else
    fail "remote installer is POSIX sh and exposes an offline source"
  fi
}

test_remote_installer_user_scope_is_idempotent_and_drift_safe() {
  local home="$test_root/remote-home"
  local script="$bundle_root/install-remote.sh"
  local drift_status=0

  mkdir -p "$home"

  if ! HOME="$home" sh "$script" --from-dir "$bundle_root" --dry-run >/dev/null 2>&1; then
    fail "remote installer user scope is idempotent and drift safe"
    return
  fi
  if [ -e "$home/.claude/skills" ]; then
    fail "remote installer user scope is idempotent and drift safe"
    return
  fi

  HOME="$home" sh "$script" --from-dir "$bundle_root" >/dev/null 2>&1
  HOME="$home" sh "$script" --from-dir "$bundle_root" >/dev/null 2>&1 ||
    {
      fail "remote installer user scope is idempotent and drift safe"
      return
    }

  printf 'drift\n' >> "$home/.claude/skills/peer-review/SKILL.md"
  HOME="$home" sh "$script" --from-dir "$bundle_root" >/dev/null 2>&1 || drift_status=$?

  if [ "$drift_status" -eq 2 ] &&
    grep -Fq drift "$home/.claude/skills/peer-review/SKILL.md" &&
    HOME="$home" sh "$script" --from-dir "$bundle_root" --force >/dev/null 2>&1 &&
    ! grep -Fq drift "$home/.claude/skills/peer-review/SKILL.md" &&
    [ -f "$home/.agents/skills/route-subagents/scripts/subagent_ledger.py" ]; then
    pass "remote installer user scope is idempotent and drift safe"
  else
    fail "remote installer user scope is idempotent and drift safe"
  fi
}

test_remote_installer_refuses_symlinked_user_skills() {
  local home="$test_root/remote-symlink-home"
  local script="$bundle_root/install-remote.sh"
  local status=0

  mkdir -p "$home/.claude/skills" "$home/decoy"
  ln -s "$home/decoy" "$home/.claude/skills/ui-nitpicker"

  HOME="$home" sh "$script" --from-dir "$bundle_root" >/dev/null 2>&1 || status=$?

  if [ "$status" -eq 2 ] &&
    [ -L "$home/.claude/skills/ui-nitpicker" ] &&
    [ ! -e "$home/decoy/SKILL.md" ]; then
    pass "remote installer refuses symlinked user skill destinations"
  else
    fail "remote installer refuses symlinked user skill destinations"
  fi
}

test_remote_installer_never_touches_git_configuration() {
  local repo
  local home="$test_root/remote-git-home"
  local script="$bundle_root/install-remote.sh"

  repo="$(new_repo remote-git)"
  mkdir -p "$home"

  HOME="$home" sh "$script" --from-dir "$bundle_root" >/dev/null 2>&1

  if [ -z "$(git -C "$repo" config --local --get core.hooksPath || true)" ] &&
    [ ! -e "$repo/.collaboration-hooks" ] &&
    [ ! -e "$repo/.review-hooks.conf" ] &&
    grep -Fq "Git hooks were not activated" "$script"; then
    pass "remote installer leaves Git hooks and configuration alone"
  else
    fail "remote installer leaves Git hooks and configuration alone"
  fi
}

# store.py and subagent_ledger.py both import fcntl, which native Windows
# Python does not provide. The PowerShell installer must say so and must not
# offer a repository install that would silently produce a broken runtime.
test_remote_installer_windows_documents_posix_only_runtime() {
  local script="$bundle_root/install-remote.ps1"

  if [ -f "$script" ] &&
    grep -Fq "fcntl" "$script" &&
    grep -Fq "WSL" "$script" &&
    grep -Fq -- "-Repo is not supported on Windows PowerShell" "$script" &&
    grep -Fq "DryRun" "$script"; then
    pass "Windows installer documents the POSIX-only review runtime"
  else
    fail "Windows installer documents the POSIX-only review runtime"
  fi
}

test_subagent_routing_policy_is_bounded() {
  local skill="$bundle_root/.agents/skills/route-subagents/SKILL.md"
  local packet="$bundle_root/.agents/skills/route-subagents/references/task-packet.md"
  local tool="$bundle_root/.agents/skills/route-subagents/scripts/subagent_ledger.py"
  local ledger="$test_root/subagent-ledger.json"
  local descendant_ledger="$test_root/subagent-descendant-ledger.json"
  local descendant_observe_status
  local descendant_status
  local token

  python3 "$tool" --ledger "$ledger" init --task-id task-a --root-agent /root >/dev/null || {
    fail "Codex subagent routing enforces durable budgets and descendant reconciliation"
    return
  }
  for agent_id in /root/a /root/b /root/c; do
    token="$(python3 "$tool" --ledger "$ledger" reserve-spawn \
      --role explorer --model gpt-5.6-terra)" || {
      fail "Codex subagent routing enforces durable budgets and descendant reconciliation"
      return
    }
    python3 "$tool" --ledger "$ledger" settle-spawn \
      --token "$token" --agent-id "$agent_id" >/dev/null || {
      fail "Codex subagent routing enforces durable budgets and descendant reconciliation"
      return
    }
  done

  if python3 "$tool" --ledger "$ledger" reserve-spawn \
    --role explorer --model gpt-5.6-terra >/dev/null 2>&1; then
    fail "Codex subagent routing enforces durable budgets and descendant reconciliation"
    return
  fi
  # Reopening and even mistakenly re-initializing the same ledger cannot reset usage.
  if ! python3 "$tool" --ledger "$ledger" resume --task-id task-a |
    grep -q '"creations": 3' ||
    ! python3 "$tool" --ledger "$ledger" init --task-id task-a --root-agent /root |
      grep -q '"creations": 3' ||
    python3 "$tool" --ledger "$test_root/missing-ledger.json" resume \
      --task-id task-a >/dev/null 2>&1; then
    fail "Codex subagent routing enforces durable budgets and descendant reconciliation"
    return
  fi

  python3 "$tool" --ledger "$descendant_ledger" init --task-id task-b --root-agent /root >/dev/null
  token="$(python3 "$tool" --ledger "$descendant_ledger" reserve-spawn \
    --role implementer --model gpt-5.6-terra)"
  python3 "$tool" --ledger "$descendant_ledger" settle-spawn \
    --token "$token" --agent-id /root/worker >/dev/null
  python3 "$tool" --ledger "$descendant_ledger" observe-agent \
    --agent-id /root/worker/grandchild --parent-id /root/worker >/dev/null 2>&1
  descendant_observe_status="$?"
  descendant_status="$(python3 "$tool" --ledger "$descendant_ledger" status)"
  if [ "$descendant_observe_status" -ne 3 ] ||
    ! grep -q '"status": "VIOLATED"' <<<"$descendant_status" ||
    ! grep -q '"creations": 2' <<<"$descendant_status" ||
    ! grep -q '"turns": 2' <<<"$descendant_status" ||
    python3 "$tool" --ledger "$descendant_ledger" reserve-spawn \
      --role reviewer --model gpt-5.6-sol >/dev/null 2>&1 ||
    ! grep -q 'inspect the complete root agent tree' "$skill" ||
    ! grep -q 'SATISFIED / UNSATISFIED / UNCERTAIN' "$skill" ||
    ! grep -q 'Do not spawn subagents' "$packet"; then
    fail "Codex subagent routing enforces durable budgets and descendant reconciliation"
    return
  fi

  pass "Codex subagent routing enforces durable budgets and descendant reconciliation"
}

test_subagent_ledger_requires_canonical_root() {
  local tool="$bundle_root/.agents/skills/route-subagents/scripts/subagent_ledger.py"
  local root_ledger="$test_root/subagent-root-ledger.json"
  local status

  if python3 "$tool" --ledger "$root_ledger" init --task-id missing-root >/dev/null 2>&1; then
    fail "Codex subagent ledger requires and honors the canonical root agent"
    return
  fi

  python3 "$tool" --ledger "$root_ledger" init --task-id custom-root \
    --root-agent /session/root >/dev/null
  python3 "$tool" --ledger "$root_ledger" observe-agent \
    --agent-id /session/root/direct --parent-id /session/root >/dev/null || {
    fail "Codex subagent ledger requires and honors the canonical root agent"
    return
  }
  status="$(python3 "$tool" --ledger "$root_ledger" status)"
  if ! grep -q '"creations": 1' <<<"$status" ||
    ! grep -q '"status": "ACTIVE"' <<<"$status"; then
    fail "Codex subagent ledger requires and honors the canonical root agent"
    return
  fi

  pass "Codex subagent ledger requires and honors the canonical root agent"
}

test_subagent_ledger_baselines_historical_agents() {
  local tool="$bundle_root/.agents/skills/route-subagents/scripts/subagent_ledger.py"
  local ledger="$test_root/subagent-baseline-ledger.json"
  local status

  python3 "$tool" --ledger "$ledger" init --task-id baseline \
    --root-agent /session/root \
    --baseline-agent /session/root/old-worker \
    --baseline-agent /session/root/old-worker/descendant >/dev/null || {
    fail "Codex subagent ledger does not charge historical baseline agents"
    return
  }
  python3 "$tool" --ledger "$ledger" observe-agent \
    --agent-id /session/root/old-worker --parent-id /session/root >/dev/null || {
    fail "Codex subagent ledger does not charge historical baseline agents"
    return
  }
  python3 "$tool" --ledger "$ledger" observe-agent \
    --agent-id /session/root/old-worker/descendant \
    --parent-id /session/root/old-worker >/dev/null || {
    fail "Codex subagent ledger does not charge historical baseline agents"
    return
  }
  status="$(python3 "$tool" --ledger "$ledger" status)"
  if ! grep -q '"version": 2' "$ledger" ||
    ! grep -q '"root_agent": "/session/root"' <<<"$status" ||
    ! grep -q '"creations": 0' <<<"$status" ||
    ! grep -q '"turns": 0' <<<"$status" ||
    ! grep -q '"status": "ACTIVE"' <<<"$status" ||
    python3 "$tool" --ledger "$ledger" init --task-id baseline \
      --root-agent /session/root \
      --baseline-agent /session/root/old-worker \
      --baseline-agent /session/root/old-worker/descendant \
      --baseline-agent /session/root/new-worker >/dev/null 2>&1; then
    fail "Codex subagent ledger does not charge historical baseline agents"
    return
  fi

  pass "Codex subagent ledger does not charge historical baseline agents"
}

test_subagent_ledger_rejects_baseline_spawn_settlement() {
  local tool="$bundle_root/.agents/skills/route-subagents/scripts/subagent_ledger.py"
  local ledger="$test_root/subagent-baseline-settlement-ledger.json"
  local token

  python3 "$tool" --ledger "$ledger" init --task-id baseline-settlement \
    --root-agent /session/root \
    --baseline-agent /session/root/old-worker >/dev/null
  token="$(python3 "$tool" --ledger "$ledger" reserve-spawn \
    --role explorer --model gpt-5.6-terra)"
  if python3 "$tool" --ledger "$ledger" settle-spawn \
    --token "$token" --agent-id /session/root/old-worker >/dev/null 2>&1; then
    fail "Codex subagent ledger rejects baseline ids during spawn settlement"
    return
  fi
  if ! python3 - "$ledger" "$token" <<'PY'
import json
import sys

ledger, token = sys.argv[1:]
state = json.loads(open(ledger, encoding="utf-8").read())
assert "/session/root/old-worker" not in state["agents"]
assert state["reservations"][token]["status"] == "RESERVED"
assert state["usage"] == {"creations": 1, "turns": 1}
PY
  then
    fail "Codex subagent ledger rejects baseline ids during spawn settlement"
    return
  fi
  python3 "$tool" --ledger "$ledger" settle-spawn \
    --token "$token" --agent-id /session/root/new-worker >/dev/null || {
    fail "Codex subagent ledger rejects baseline ids during spawn settlement"
    return
  }

  pass "Codex subagent ledger rejects baseline ids during spawn settlement"
}

test_subagent_ledger_reconciles_pending_spawn() {
  local tool="$bundle_root/.agents/skills/route-subagents/scripts/subagent_ledger.py"
  local ledger="$test_root/subagent-pending-ledger.json"
  local pending_token
  local status
  local token

  python3 "$tool" --ledger "$ledger" init --task-id pending \
    --root-agent /session/root >/dev/null
  for agent_id in /session/root/one /session/root/two; do
    token="$(python3 "$tool" --ledger "$ledger" reserve-spawn \
      --role explorer --model gpt-5.6-terra)"
    python3 "$tool" --ledger "$ledger" settle-spawn \
      --token "$token" --agent-id "$agent_id" >/dev/null
  done
  pending_token="$(python3 "$tool" --ledger "$ledger" reserve-spawn \
    --role explorer --model gpt-5.6-terra)"
  python3 "$tool" --ledger "$ledger" observe-agent \
    --agent-id /session/root/recovered --parent-id /session/root >/dev/null || {
    fail "Codex subagent ledger reconciles an observed child with its pending spawn"
    return
  }
  # A delayed spawn response may still attempt the original settlement; it is idempotent.
  python3 "$tool" --ledger "$ledger" settle-spawn \
    --token "$pending_token" --agent-id /session/root/recovered >/dev/null || {
    fail "Codex subagent ledger reconciles an observed child with its pending spawn"
    return
  }
  status="$(python3 "$tool" --ledger "$ledger" status)"
  if ! grep -q '"creations": 3' <<<"$status" ||
    ! grep -q '"turns": 3' <<<"$status" ||
    ! grep -q '"status": "ACTIVE"' <<<"$status" ||
    ! grep -q '"agent_id": "/session/root/recovered"' <<<"$status" ||
    grep -q '"status": "PENDING"' <<<"$status" ||
    [ -z "$pending_token" ]; then
    fail "Codex subagent ledger reconciles an observed child with its pending spawn"
    return
  fi

  pass "Codex subagent ledger reconciles an observed child with its pending spawn"
}

test_subagent_ledger_rejects_multiple_pending_spawns() {
  local tool="$bundle_root/.agents/skills/route-subagents/scripts/subagent_ledger.py"
  local ledger="$test_root/subagent-multiple-pending-ledger.json"
  local status

  python3 "$tool" --ledger "$ledger" init --task-id multiple-pending \
    --root-agent /session/root >/dev/null
  python3 "$tool" --ledger "$ledger" reserve-spawn \
    --role explorer --model gpt-5.6-terra >/dev/null
  if python3 "$tool" --ledger "$ledger" reserve-spawn \
    --role implementer --model gpt-5.6-terra >/dev/null 2>&1; then
    fail "Codex subagent ledger permits only one unresolved spawn reservation"
    return
  fi
  status="$(python3 "$tool" --ledger "$ledger" status)"
  if ! grep -q '"creations": 1' <<<"$status" ||
    ! grep -q '"turns": 1' <<<"$status" ||
    ! grep -q '"status": "ACTIVE"' <<<"$status"; then
    fail "Codex subagent ledger permits only one unresolved spawn reservation"
    return
  fi

  pass "Codex subagent ledger permits only one unresolved spawn reservation"
}

test_subagent_ledger_closes_charged_failed_spawn() {
  local tool="$bundle_root/.agents/skills/route-subagents/scripts/subagent_ledger.py"
  local ledger="$test_root/subagent-failed-spawn-ledger.json"
  local failed_token
  local next_token
  local status

  python3 "$tool" --ledger "$ledger" init --task-id failed-spawn \
    --root-agent /session/root >/dev/null
  failed_token="$(python3 "$tool" --ledger "$ledger" reserve-spawn \
    --role explorer --model gpt-5.6-terra)"
  if python3 "$tool" --ledger "$ledger" fail-spawn \
    --token "$failed_token" --reason "CLI rejected the spawn" >/dev/null 2>&1; then
    fail "Codex subagent ledger closes charged failed spawns after tree reconciliation"
    return
  fi
  python3 "$tool" --ledger "$ledger" fail-spawn \
    --token "$failed_token" --reason "CLI rejected the spawn" \
    --tree-reconciled >/dev/null || {
    fail "Codex subagent ledger closes charged failed spawns after tree reconciliation"
    return
  }
  next_token="$(python3 "$tool" --ledger "$ledger" reserve-spawn \
    --role implementer --model gpt-5.6-terra)" || {
    fail "Codex subagent ledger closes charged failed spawns after tree reconciliation"
    return
  }
  status="$(python3 "$tool" --ledger "$ledger" status)"
  if ! grep -q '"creations": 2' <<<"$status" ||
    ! grep -q '"turns": 2' <<<"$status" ||
    ! grep -q '"status": "FAILED"' <<<"$status" ||
    ! grep -q '"tree_reconciled": true' <<<"$status" ||
    [ -z "$next_token" ]; then
    fail "Codex subagent ledger closes charged failed spawns after tree reconciliation"
    return
  fi

  pass "Codex subagent ledger closes charged failed spawns after tree reconciliation"
}

test_subagent_ledger_rejects_prebaseline_schema() {
  local tool="$bundle_root/.agents/skills/route-subagents/scripts/subagent_ledger.py"
  local ledger="$test_root/subagent-legacy-ledger.json"

  cat >"$ledger" <<'EOF'
{
  "version": 1,
  "task_id": "legacy",
  "root_agent": "/root",
  "status": "ACTIVE",
  "caps": {"creations": 3, "turns": 4},
  "usage": {"creations": 0, "turns": 0},
  "agents": {},
  "reservations": {},
  "violations": [],
  "events": []
}
EOF

  if python3 "$tool" --ledger "$ledger" resume --task-id legacy >/dev/null 2>&1; then
    fail "Codex subagent ledger rejects schemas that predate task baselines"
    return
  fi

  pass "Codex subagent ledger rejects schemas that predate task baselines"
}

test_drift_refusal() {
  local repo
  repo="$(new_repo drift)"
  "$bundle_root/install.sh" --repo "$repo" >/dev/null
  printf '%s\n' "# local policy" >> "$repo/.claude/skills/peer-review/SKILL.md"

  if ! "$bundle_root/install.sh" --repo "$repo" >/dev/null 2>&1 &&
    grep -q '# local policy' "$repo/.claude/skills/peer-review/SKILL.md"; then
    pass "install refuses and preserves locally drifted skills"
  else
    fail "install refuses and preserves locally drifted skills"
  fi
}

test_explicit_force() {
  local repo
  repo="$(new_repo force)"
  "$bundle_root/install.sh" --repo "$repo" >/dev/null
  printf '%s\n' "# locally-modified" >> "$repo/.claude/skills/peer-review/SKILL.md"

  if "$bundle_root/install.sh" --repo "$repo" --force >/dev/null 2>&1 &&
    ! grep -q '^# locally-modified$' "$repo/.claude/skills/peer-review/SKILL.md"; then
    pass "explicit force updates drifted bundled files"
  else
    fail "explicit force updates drifted bundled files"
  fi
}

test_symlink_refusal() {
  local repo
  local external_skill="$test_root/external-skill"
  repo="$(new_repo symlink)"
  mkdir -p "$repo/.claude/skills" "$external_skill"
  printf '%s\n' "external" > "$external_skill/SKILL.md"
  ln -s "$external_skill" "$repo/.claude/skills/peer-review"

  if ! "$bundle_root/install.sh" --repo "$repo" --force >/dev/null 2>&1 &&
    grep -q '^external$' "$external_skill/SKILL.md"; then
    pass "install never writes through a symlinked destination"
  else
    fail "install never writes through a symlinked destination"
  fi
}

test_doctor_is_read_only() {
  local repo
  local before
  local after
  repo="$(new_repo doctor)"
  before="$(git -C "$repo" status --porcelain=v1)"

  if "$bundle_root/doctor.sh" --repo "$repo" --skip-archives >/dev/null; then
    after="$(git -C "$repo" status --porcelain=v1)"
    if [ "$before" = "$after" ] &&
      [ -z "$(git -C "$repo" config --local --get core.hooksPath || true)" ]; then
      pass "doctor reports capabilities without mutation"
      return
    fi
  fi
  fail "doctor reports capabilities without mutation"
}

test_bootstrap_activation() {
  local repo
  repo="$(new_repo bootstrap)"

  if "$bundle_root/bootstrap.sh" \
    --repo "$repo" \
    --activate \
    --profile generic >/dev/null &&
    [ "$(git -C "$repo" config --local --get core.hooksPath)" = ".collaboration-hooks" ] &&
    [ -x "$repo/.collaboration-hooks/pre-commit" ] &&
    [ -x "$repo/.collaboration-hooks/commit-msg" ] &&
    [ -x "$repo/.collaboration-hooks/pre-push" ] &&
    ! grep -Eq '^[[:space:]]*AI_REVIEW_ENABLED=1' "$repo/.review-hooks.conf"; then
    pass "bootstrap explicitly activates deterministic gates without AI review"
  else
    fail "bootstrap explicitly activates deterministic gates without AI review"
  fi
}

test_claude_alert_configuration() {
  local settings_root="$test_root/claude-alert"
  local settings_path="$settings_root/settings.json"

  mkdir -p "$settings_root"
  printf '%s\n' '{"theme":"dark"}' >"$settings_path"
  if python3 "$bundle_root/scripts/configure-claude-alert.py" \
    --settings "$settings_path" >/dev/null &&
    python3 - "$settings_path" <<'PY'
import json
import pathlib
import sys

value = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
raise SystemExit(
    0
    if value.get("theme") == "dark"
    and value.get("preferredNotifChannel") == "terminal_bell"
    else 1
)
PY
  then
    pass "Claude alert setup preserves settings and enables the terminal bell"
  else
    fail "Claude alert setup preserves settings and enables the terminal bell"
  fi
}

test_peer_runner_dry_runs() {
  local repo
  local deliberation
  local prompt="$test_root/peer-prompt.md"
  local preferences="$test_root/preferences.json"
  repo="$(new_repo peer-dry-run)"
  deliberation="$(new_deliberation "$repo")"
  printf '%s\n' "Challenge this proposal." >"$prompt"
  cp "$bundle_root/preferences.example.json" "$preferences"

  # Capture, then match. Piping straight into `grep -q` makes this flaky: grep
  # exits on the first match, the runner takes SIGPIPE, and under `pipefail`
  # the pipeline reports 141 even though the runner behaved correctly. That is
  # the same failure mode the review-execution architecture documents.
  local claude_out
  local codex_out
  claude_out="$(
    "$bundle_root/.agents/skills/deliberate-with-peer/scripts/run-claude-peer.sh" \
      --repo "$repo" \
      --prompt-file "$prompt" \
      --deliberation-file "$deliberation" \
      --preferences "$preferences" \
      --dry-run 2>&1
  )"
  codex_out="$(
    "$bundle_root/.claude/skills/deliberate-with-peer/scripts/run-codex-peer.sh" \
      --repo "$repo" \
      --prompt-file "$prompt" \
      --deliberation-file "$deliberation" \
      --preferences "$preferences" \
      --dry-run 2>&1
  )"

  if printf '%s' "$claude_out" | grep -q 'model: claude-fable-5' &&
    printf '%s' "$codex_out" | grep -q 'model: gpt-5.6-sol'; then
    pass "peer runners resolve configurable models without launching either CLI"
  else
    fail "peer runners resolve configurable models without launching either CLI"
  fi
}

test_peer_runner_outputs() {
  local repo
  local deliberation
  local prompt="$test_root/peer-output-prompt.md"
  local fake_bin="$test_root/fake-peer-bin"
  repo="$(new_repo peer-output)"
  deliberation="$(new_deliberation "$repo")"
  printf '%s\n' "Ground and challenge this." >"$prompt"
  mkdir -p "$fake_bin"

  cat >"$fake_bin/claude" <<'EOF'
#!/usr/bin/env bash
cat >/dev/null
printf '%s\n' '{"type":"result","result":"Claude grounded position"}'
EOF
  cat >"$fake_bin/codex" <<'EOF'
#!/usr/bin/env bash
output_file=""
while [ "$#" -gt 0 ]; do
  if [ "$1" = "-o" ]; then
    output_file="$2"
    shift 2
  else
    shift
  fi
done
cat >/dev/null
printf '%s\n' "Codex grounded position" >"$output_file"
printf '%s\n' '{"type":"thread.started","thread_id":"11111111-1111-1111-1111-111111111111"}'
EOF
  chmod +x "$fake_bin/claude" "$fake_bin/codex"

  if PATH="$fake_bin:$PATH" \
    "$bundle_root/.agents/skills/deliberate-with-peer/scripts/run-claude-peer.sh" \
      --repo "$repo" \
      --prompt-file "$prompt" \
      --deliberation-file "$deliberation" 2>/dev/null |
      grep -q 'Claude grounded position' &&
    PATH="$fake_bin:$PATH" \
      "$bundle_root/.claude/skills/deliberate-with-peer/scripts/run-codex-peer.sh" \
      --repo "$repo" \
      --prompt-file "$prompt" \
      --deliberation-file "$deliberation" 2>/dev/null |
      grep -q 'Codex grounded position'; then
    pass "peer runners capture bounded responses from both CLIs"
  else
    fail "peer runners capture bounded responses from both CLIs"
  fi
}

test_cross_environment_protocol_stays_synced() {
  if cmp -s \
    "$bundle_root/.agents/skills/deliberate-with-peer/references/protocol.md" \
    "$bundle_root/.claude/skills/deliberate-with-peer/references/protocol.md" &&
    cmp -s \
      "$bundle_root/.agents/skills/deliberate-with-peer/references/deliberation-template.md" \
      "$bundle_root/.claude/skills/deliberate-with-peer/references/deliberation-template.md" &&
    cmp -s \
      "$bundle_root/.agents/skills/deliberate-with-peer/scripts/read-preference.py" \
      "$bundle_root/.claude/skills/deliberate-with-peer/scripts/read-preference.py"; then
    pass "cross-environment deliberation protocol remains synchronized"
  else
    fail "cross-environment deliberation protocol remains synchronized"
  fi
}

test_reciprocal_frontend_audit_contract() {
  if grep -q 'C-AUDIT-' \
    "$bundle_root/.agents/skills/frontend/SKILL.md" &&
    grep -q 'frontend logic audit opportunity' \
      "$bundle_root/.claude/skills/ui-nitpicker/SKILL.md" &&
    grep -q 'Claude-authored frontend' \
      "$bundle_root/.claude/skills/peer-review/SKILL.md"; then
    pass "delegated and direct Claude frontend work expose the Codex audit"
  else
    fail "delegated and direct Claude frontend work expose the Codex audit"
  fi
}

make_dependency_path() {
  local path="$1"
  shift

  mkdir -p "$path"
  for command_name in "$@"; do
    ln -s "$(command -v "$command_name")" "$path/$command_name"
  done
}

test_dependency_check_is_profile_aware() {
  local repo
  local fake_bin="$test_root/dependency-profile-bin"
  local output
  repo="$(new_repo dependency-profile)"
  printf '%s\n' "AI_REVIEW_ENABLED=1" >"$repo/.review-hooks.conf"
  make_dependency_path "$fake_bin" git python3 rg sed awk grep find

  output="$(python3 "$bundle_root/scripts/manage-dependencies.py" \
    install \
    --repo "$repo" \
    --search-path "$fake_bin" \
    --package-manager apt \
    --dry-run 2>&1)"

  if grep -q 'apt-get install -y coreutils' <<<"$output" &&
    grep -q 'Claude, Codex, gh, and credentials remain operator-managed' <<<"$output"; then
    pass "dependency installer activates AI-review utilities without managing model credentials"
  else
    fail "dependency installer activates AI-review utilities without managing model credentials"
  fi
}

test_dependency_install_is_explicit_and_dry_runnable() {
  local repo
  local fake_bin="$test_root/dependency-install-bin"
  local output
  repo="$(new_repo dependency-install)"
  make_dependency_path "$fake_bin" git python3 sed awk grep find sha256sum

  output="$(python3 "$bundle_root/scripts/manage-dependencies.py" \
    install \
    --repo "$repo" \
    --search-path "$fake_bin" \
    --package-manager apt \
    --dry-run 2>&1)"

  if grep -q 'apt-get install -y ripgrep' <<<"$output" &&
    grep -q 'Dry run only; no packages were installed' <<<"$output"; then
    pass "dependency installation has an explicit non-mutating dry run"
  else
    fail "dependency installation has an explicit non-mutating dry run"
  fi
}

test_missing_model_clis_are_manual_capabilities() {
  local repo
  local fake_bin="$test_root/dependency-model-bin"
  local output
  repo="$(new_repo dependency-model)"
  make_dependency_path "$fake_bin" git python3 rg sed awk grep find sha256sum

  if output="$(python3 "$bundle_root/scripts/manage-dependencies.py" \
    check \
    --repo "$repo" \
    --search-path "$fake_bin" 2>&1)" &&
    grep -q 'WARN  claude' <<<"$output" &&
    grep -q 'WARN  codex' <<<"$output"; then
    pass "missing model CLIs require manual setup without blocking core installation"
  else
    fail "missing model CLIs require manual setup without blocking core installation"
  fi
}

test_deliberation_preferences_and_alerts_stay_scoped() {
  if grep -q 'claude.model' \
    "$bundle_root/.agents/skills/deliberate-with-peer/scripts/run-claude-peer.sh" &&
    grep -q 'codex.model' \
      "$bundle_root/.claude/skills/deliberate-with-peer/scripts/run-codex-peer.sh" &&
    ! grep -Rq 'codex-claude-skills/preferences.json' \
      "$bundle_root/.agents/skills/frontend" \
      "$bundle_root/.claude/skills/peer-review" &&
    ! grep -Rq "printf.*\\\\a" \
      "$bundle_root/.agents/skills/deliberate-with-peer/scripts" \
      "$bundle_root/.agents/skills/frontend/scripts"; then
    pass "expensive model preferences and Claude notifications remain narrowly scoped"
  else
    fail "expensive model preferences and Claude notifications remain narrowly scoped"
  fi
}

# Every skill that authors code must state the test-first contract, and must
# state that exceptions are named rather than taken silently. A rule with no
# stated exception gets ignored wholesale the first time it does not fit.
test_test_first_contract_is_stated_everywhere() {
  local missing=""
  local path

  for path in \
    ".claude/skills/implementation/SKILL.md" \
    ".claude/skills/implementation/references/implementation-prompt-template.md" \
    ".claude/skills/implementation/references/validation-and-handoff.md" \
    ".claude/skills/ui-nitpicker/SKILL.md" \
    ".claude/skills/peer-review/SKILL.md" \
    ".agents/skills/frontend/SKILL.md" \
    ".agents/skills/route-subagents/SKILL.md" \
    ".agents/skills/route-subagents/references/task-packet.md"; do
    if ! grep -qiE 'failing test|test before|test-first|old behavior' \
      "$bundle_root/$path"; then
      missing="$missing $path(rule)"
    fi
    if ! grep -qiE 'exception|no test applies' "$bundle_root/$path"; then
      missing="$missing $path(exception)"
    fi
  done

  if [ -z "$missing" ]; then
    pass "test-first contract is stated in every code-authoring skill"
  else
    fail "test-first contract is stated in every code-authoring skill:$missing"
  fi
}

# Slash access ships as skills, because a skill is invocable as /<name> and
# already flows through install.sh, doctor.sh, and package.sh. Both live in
# both trees: a user may be sitting in Codex rather than Claude.
test_slash_skills_exist_in_both_environments() {
  local missing=""
  local name
  local tree

  for tree in .claude .agents; do
    for name in collab-config session-handoff; do
      local skill="$bundle_root/$tree/skills/$name/SKILL.md"
      if [ ! -f "$skill" ]; then
        missing="$missing $tree/$name(absent)"
        continue
      fi
      head -1 "$skill" | grep -q '^---$' ||
        missing="$missing $tree/$name(frontmatter)"
      grep -q "^name: $name$" "$skill" || missing="$missing $tree/$name(name)"
      grep -q '^description: ' "$skill" ||
        missing="$missing $tree/$name(description)"
    done
  done

  # Codex skills carry an interface file so they surface in that environment.
  for name in collab-config session-handoff; do
    [ -f "$bundle_root/.agents/skills/$name/agents/openai.yaml" ] ||
      missing="$missing $name(openai.yaml)"
  done

  if [ -z "$missing" ]; then
    pass "slash skills exist in both environments with valid frontmatter"
  else
    fail "slash skills exist in both environments:$missing"
  fi
}

# One editor for the whole configuration surface, not one per feature.
test_collab_config_covers_every_settings_group() {
  local missing=""
  local tree
  local group

  for tree in .claude .agents; do
    local skill="$bundle_root/$tree/skills/collab-config/SKILL.md"
    if [ ! -f "$skill" ]; then
      missing="$missing $tree(absent)"
      continue
    fi
    for group in providers billing testPolicy peerAudit deliberation session; do
      grep -q "$group" "$skill" || missing="$missing $tree/$group"
    done
    grep -q 'configure_session_governor.py' "$skill" ||
      missing="$missing $tree(governor)"
    grep -qi 'never activates\|does not activate\|no action' "$skill" ||
      missing="$missing $tree(inert)"
  done

  if [ -z "$missing" ]; then
    pass "collab-config covers every settings group in both environments"
  else
    fail "collab-config covers every settings group:$missing"
  fi
}

# The governor instruments Claude Code transcripts and hooks. Whether Codex
# exposes an equivalent has not been confirmed, so the Codex-side skill must
# say so rather than implying parity.
test_codex_side_states_the_governor_limitation() {
  local skill="$bundle_root/.agents/skills/collab-config/SKILL.md"

  if [ -f "$skill" ] &&
    grep -qi 'Claude Code' "$skill" &&
    grep -qi 'not confirmed\|unconfirmed\|does not instrument' "$skill"; then
    pass "Codex-side config states the governor's confirmed scope"
  else
    fail "Codex-side config states the governor's confirmed scope"
  fi
}

# The handoff skill must write the artifact the delegation runner validates, so
# a cost-driven handoff and a delegated one are interchangeable.
test_written_handoff_carries_its_own_activation_prompt() {
  local doc="$bundle_root/plans/agent-handoffs/session-cost-governance.md"
  local missing=""
  local marker

  if [ ! -f "$doc" ]; then
    pass "no written handoff to check"
    return
  fi
  for marker in "## Start here" "### Activation prompt" "### Exact next prompt"; do
    grep -Fq "$marker" "$doc" || missing="$missing [$marker]"
  done
  # The activation prompt must name the file, or it cannot bootstrap itself.
  grep -Fq "plans/agent-handoffs/session-cost-governance.md" "$doc" ||
    missing="$missing [self-reference]"

  if [ -z "$missing" ]; then
    pass "written handoff carries its own activation prompt"
  else
    fail "written handoff carries its own activation prompt:$missing"
  fi
}

test_session_handoff_skill_matches_the_backlog_contract() {
  local missing=""
  local marker
  local tree
  local skill

  for tree in .claude .agents; do
    skill="$bundle_root/$tree/skills/session-handoff/SKILL.md"
    if [ ! -f "$skill" ]; then
      missing="$missing $tree(absent)"
      continue
    fi
    for marker in \
      "plans/agent-handoffs/" \
      "## Start here" \
      "### Activation prompt" \
      "Status:" \
      "Next owner:" \
      "## Codex queue" \
      "## Claude queue" \
      "## Codex return queue" \
      "## Resume instructions" \
      "### Exact next prompt"; do
      grep -Fq "$marker" "$skill" || missing="$missing $tree[$marker]"
    done
  done

  if [ -z "$missing" ]; then
    pass "session-handoff skill writes the validated backlog contract"
  else
    fail "session-handoff skill writes the validated backlog contract:$missing"
  fi
}


# Test-first is the default, not a mandate: a shared tool cannot impose a
# workflow on every repository that installs it.
test_test_policy_is_configurable() {
  local missing=""

  grep -q 'testPolicy' "$bundle_root/preferences.example.json" ||
    missing="$missing preferences.example.json"
  grep -q 'testPolicy' \
    "$bundle_root/.claude/skills/implementation/SKILL.md" ||
    missing="$missing implementation"
  # Same three-state vocabulary as the existing peerAudit policy.
  grep -qi 'required' "$bundle_root/preferences.example.json" ||
    missing="$missing required-state"

  if [ -z "$missing" ]; then
    pass "test-first policy is configurable with a documented default"
  else
    fail "test-first policy is configurable with a documented default:$missing"
  fi
}

test_bootstrap_offers_the_session_governor() {
  if grep -q 'session-governor' "$bundle_root/bootstrap.sh" &&
    grep -q 'configure_session_governor.py' "$bundle_root/bootstrap.sh" &&
    "$bundle_root/bootstrap.sh" --help 2>&1 | grep -q 'session-governor'; then
    pass "bootstrap offers the session governor explicitly"
  else
    fail "bootstrap offers the session governor explicitly"
  fi
}

test_session_governor_suite() {
  # No -t: tests/ is not an importable package, and the start directory becomes
  # the top level. This matches review-hooks/tests/run.sh.
  if python3 -m unittest discover -s "$bundle_root/tests" \
    -p 'test_session_governor.py' >/dev/null 2>&1; then
    pass "session governor unit suite passes"
  else
    fail "session governor unit suite passes"
  fi
}

test_resolve_config_suite() {
  if python3 -m unittest discover -s "$bundle_root/tests" \
    -p 'test_resolve_config.py' >/dev/null 2>&1; then
    pass "configuration resolver unit suite passes"
  else
    fail "configuration resolver unit suite passes"
  fi
}

# Operator-local state must not ride along in a published artifact. A
# settings file inside the archive reads as shipped bundle policy even though
# install.sh never applies one, and review evidence can quote the diff it
# reviewed.
test_release_archives_exclude_local_state() {
  local work="$test_root/hygiene"
  mkdir -p "$work"

  # Copy the bundle inputs without the committed archives, so the build below
  # writes into the throwaway copy and never touches the real ones.
  (
    cd "$bundle_root" &&
      tar -cf - \
        --exclude=codex-claude-skills.tar.gz \
        --exclude=codex-claude-skills.zip \
        --exclude=.git \
        .
  ) | (cd "$work" && tar -xf -) || {
    fail "release archives exclude operator-local state (fixture copy failed)"
    return
  }

  printf '{"hooks":{}}\n' > "$work/.claude/settings.json"
  printf '{"hooks":{}}\n' > "$work/.claude/settings.local.json"
  mkdir -p "$work/ai-reviews/runs/fixture"
  printf 'local evidence\n' > "$work/ai-reviews/runs/fixture/report.md"

  if ! "$work/package.sh" >/dev/null 2>&1; then
    fail "release archives exclude operator-local state (build failed)"
    return
  fi

  local leaked=""
  local listing
  listing="$(tar -tzf "$work/codex-claude-skills.tar.gz" 2>/dev/null)"
  printf '%s\n' "$listing" | grep -q 'settings\.json' &&
    leaked="$leaked tar:settings.json"
  printf '%s\n' "$listing" | grep -q 'settings\.local\.json' &&
    leaked="$leaked tar:settings.local.json"
  printf '%s\n' "$listing" | grep -q 'ai-reviews' &&
    leaked="$leaked tar:ai-reviews"

  listing="$(python3 -m zipfile -l "$work/codex-claude-skills.zip" 2>/dev/null)"
  printf '%s\n' "$listing" | grep -q 'settings\.json' &&
    leaked="$leaked zip:settings.json"
  printf '%s\n' "$listing" | grep -q 'ai-reviews' &&
    leaked="$leaked zip:ai-reviews"

  # The build must still have produced a real bundle, or excluding everything
  # would pass this test trivially.
  printf '%s\n' "$listing" | grep -q 'skills/collab-config/SKILL.md' ||
    leaked="$leaked zip:bundle-missing"

  if [ -z "$leaked" ]; then
    pass "release archives exclude operator-local state"
  else
    fail "release archives leak operator-local state:$leaked"
  fi
}

test_gitignore_covers_operator_local_state() {
  local missing=""
  local path

  for path in \
    .claude/settings.json \
    .claude/settings.local.json \
    .agents/settings.json \
    ai-reviews/runs/x/report.md; do
    git -C "$bundle_root" check-ignore -q "$path" ||
      missing="$missing $path"
  done

  if [ -z "$missing" ]; then
    pass "gitignore covers operator-local state"
  else
    fail "gitignore does not cover:$missing"
  fi
}

test_skill_alias_suite() {
  if python3 -m unittest discover -s "$bundle_root/tests" \
    -p 'test_skill_aliases.py' >/dev/null 2>&1; then
    pass "provider-neutral skill names and their aliases agree"
  else
    fail "provider-neutral skill names and their aliases agree"
  fi
}

# The shipped example must actually exercise the resolver, or it documents a
# shape nothing reads.
test_example_preferences_resolve() {
  local resolver="$bundle_root/.claude/skills/collab-config/scripts/resolve_config.py"

  if python3 "$resolver" --user-config "$bundle_root/preferences.example.json" \
      --skill ui-nitpicker | grep -q '"model": "claude-fable-5"' &&
    python3 "$resolver" --user-config "$bundle_root/preferences.example.json" \
      --skill codex-review | grep -q '"sandbox": "read-only"' &&
    [ "$(python3 "$resolver" --user-config "$bundle_root/preferences.example.json" \
      --policy testPolicy)" = "required" ]; then
    pass "shipped example preferences resolve to concrete values"
  else
    fail "shipped example preferences resolve to concrete values"
  fi
}

# Both trees ship identical executables, as the bundle already does for
# read-preference.py.
test_collab_config_scripts_stay_synced() {
  local synced=1
  local name
  for name in session_governor.py configure_session_governor.py resolve_config.py; do
    cmp -s "$bundle_root/.claude/skills/collab-config/scripts/$name" \
      "$bundle_root/.agents/skills/collab-config/scripts/$name" || synced=0
  done
  if [ "$synced" = "1" ]; then
    pass "collab-config scripts stay synchronized across environments"
  else
    fail "collab-config scripts stay synchronized across environments"
  fi
}

test_session_governor_configurator_suite() {
  if python3 -m unittest discover -s "$bundle_root/tests" \
    -p 'test_configure_session_governor.py' >/dev/null 2>&1; then
    pass "session governor configurator unit suite passes"
  else
    fail "session governor configurator unit suite passes"
  fi
}

# Registering the hook must never damage an existing settings file, and must
# never activate anything without an explicit action flag.
test_governor_configurator_preserves_foreign_settings() {
  local settings="$test_root/governor-settings.json"
  local status=0

  cat > "$settings" <<'JSON'
{
  "theme": "dark",
  "preferredNotifChannel": "terminal_bell",
  "hooks": {
    "PostToolUse": [
      { "matcher": "Write|Edit", "hooks": [{ "type": "command", "command": "prettier" }] }
    ]
  }
}
JSON

  python3 "$bundle_root/.claude/skills/collab-config/scripts/configure_session_governor.py" \
    --settings "$settings" --enable --events UserPromptSubmit,PreCompact \
    --billing plan >/dev/null 2>&1 || status=1

  if [ "$status" -eq 0 ] &&
    python3 - "$settings" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
assert data["theme"] == "dark", "theme lost"
assert data["preferredNotifChannel"] == "terminal_bell", "notif channel lost"
assert data["hooks"]["PostToolUse"][0]["hooks"][0]["command"] == "prettier", "foreign hook lost"
for event in ("UserPromptSubmit", "PreCompact"):
    commands = [e["command"] for g in data["hooks"][event] for e in g["hooks"]]
    assert any("session_governor.py" in c for c in commands), event
PY
  then
    pass "governor configurator merges without damaging existing settings"
  else
    fail "governor configurator merges without damaging existing settings"
  fi
}

test_governor_configurator_refuses_to_guess() {
  local settings="$test_root/governor-noguess.json"
  printf '%s\n' '{"theme":"dark"}' > "$settings"

  # No action flag and no TTY: it must refuse rather than pick an action.
  if ! python3 "$bundle_root/.claude/skills/collab-config/scripts/configure_session_governor.py" \
    --settings "$settings" >/dev/null 2>&1 &&
    grep -Fq '"theme":"dark"' "$settings"; then
    pass "governor configurator refuses to act without an explicit choice"
  else
    fail "governor configurator refuses to act without an explicit choice"
  fi
}

# The governor must never fire on a long session that stayed on one task, and
# must never price a model whose rate is not published.
test_session_governor_is_conservative() {
  local transcript="$test_root/governor-on-task.jsonl"
  local out

  : > "$transcript"
  local i
  for i in $(seq 1 14); do
    printf '%s\n' "{\"type\":\"assistant\",\"isSidechain\":false,\"timestamp\":\"2026-08-04T02:00:00.000Z\",\"message\":{\"model\":\"claude-opus-5\",\"content\":[{\"type\":\"tool_use\",\"name\":\"Read\",\"input\":{\"file_path\":\"same.py\"}}],\"usage\":{\"input_tokens\":1,\"output_tokens\":10,\"cache_read_input_tokens\":17078,\"cache_creation_input_tokens\":174070,\"cache_creation\":{\"ephemeral_5m_input_tokens\":174070,\"ephemeral_1h_input_tokens\":0}}}}" >> "$transcript"
  done

  out="$(python3 "$bundle_root/.claude/skills/collab-config/scripts/session_governor.py" \
    --transcript "$transcript" --billing api 2>&1)"

  if [ "$?" -eq 0 ] &&
    ! printf '%s' "$out" | grep -q "RECOMMEND HANDOFF" &&
    printf '%s' "$out" | grep -q "Rebuilds: 14"; then
    pass "session governor stays quiet on an expensive but on-task session"
  else
    fail "session governor stays quiet on an expensive but on-task session"
  fi
}

test_spend_ledger_settles_to_actual_spend() {
  local repo
  repo="$(new_repo spend-ledger)"

  if PYTHONPATH="$bundle_root/review-hooks" python3 - "$repo" <<'EOF'
import sys

from review_gate.adapter import ClaudeAdapter
from review_gate.store import SpendLedger

repo = sys.argv[1]
ledger = SpendLedger(repo)

reserved, total = ledger.reserve("run-1", 2.0, 25.0, 24)
assert reserved and total == 0.0, (reserved, total)
assert ledger.settle("run-1", 0.0375)

# The next run charges the settled cents, not the reserved cap.
reserved, total = ledger.reserve("run-2", 2.0, 25.0, 24)
assert reserved and abs(total - 0.0375) < 1e-9, (reserved, total)

# Settling an unknown run or a bad amount changes nothing.
assert not ledger.settle("missing-run", 1.0)
assert not ledger.settle("run-2", -1.0)
reserved, total = ledger.reserve("run-3", 2.0, 25.0, 24)
assert reserved and abs(total - 2.0375) < 1e-9, (reserved, total)

# The envelope parser feeds the settlement and rejects junk.
text, cost = ClaudeAdapter.parse_envelope(
    '{"result": "VERDICT: SAFE", "total_cost_usd": 0.031}'
)
assert text == "VERDICT: SAFE" and cost == 0.031, (text, cost)
assert ClaudeAdapter.parse_envelope("plain text") == (None, None)
assert ClaudeAdapter.parse_envelope(
    '{"result": 5, "total_cost_usd": true}'
) == (None, None)

# Non-finite costs cannot poison the window into permitting all spend.
assert ClaudeAdapter.parse_envelope(
    '{"result": "x", "total_cost_usd": NaN}'
) == ("x", None)
assert not ledger.settle("run-2", float("nan"))
assert not ledger.settle("run-2", float("inf"))

# Settled amounts round up, never down.
assert ledger.settle("run-3", 0.00001)
reserved, total = ledger.reserve("run-4", 2.0, 25.0, 24)
assert reserved and abs(total - 2.0376) < 1e-9, (reserved, total)
EOF
  then
    pass "spend ledger settles reservations to reported actual spend"
  else
    fail "spend ledger settles reservations to reported actual spend"
  fi
}

test_install_is_inactive
test_remote_installer_is_posix_and_offline_testable
test_remote_installer_user_scope_is_idempotent_and_drift_safe
test_remote_installer_refuses_symlinked_user_skills
test_remote_installer_never_touches_git_configuration
test_remote_installer_windows_documents_posix_only_runtime
test_subagent_routing_policy_is_bounded
test_subagent_ledger_requires_canonical_root
test_subagent_ledger_baselines_historical_agents
test_subagent_ledger_rejects_baseline_spawn_settlement
test_subagent_ledger_reconciles_pending_spawn
test_subagent_ledger_rejects_multiple_pending_spawns
test_subagent_ledger_closes_charged_failed_spawn
test_subagent_ledger_rejects_prebaseline_schema
test_drift_refusal
test_explicit_force
test_symlink_refusal
test_doctor_is_read_only
test_bootstrap_activation
test_claude_alert_configuration
test_peer_runner_dry_runs
test_peer_runner_outputs
test_cross_environment_protocol_stays_synced
test_reciprocal_frontend_audit_contract
test_dependency_check_is_profile_aware
test_dependency_install_is_explicit_and_dry_runnable
test_missing_model_clis_are_manual_capabilities
test_deliberation_preferences_and_alerts_stay_scoped
test_test_first_contract_is_stated_everywhere
test_test_policy_is_configurable
test_slash_skills_exist_in_both_environments
test_collab_config_covers_every_settings_group
test_codex_side_states_the_governor_limitation
test_session_handoff_skill_matches_the_backlog_contract
test_written_handoff_carries_its_own_activation_prompt
test_bootstrap_offers_the_session_governor
test_session_governor_suite
test_session_governor_configurator_suite
test_resolve_config_suite
test_skill_alias_suite
test_release_archives_exclude_local_state
test_gitignore_covers_operator_local_state
test_example_preferences_resolve
test_collab_config_scripts_stay_synced
test_session_governor_is_conservative
test_governor_configurator_preserves_foreign_settings
test_governor_configurator_refuses_to_guess
test_spend_ledger_settles_to_actual_spend

if [ "$failures" -gt 0 ]; then
  echo "$failures of $tests tests failed" >&2
  exit 1
fi

echo "all $tests tests passed"
