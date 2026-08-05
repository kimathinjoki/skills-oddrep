---
name: collab-config
description: View or change how this collaboration bundle is configured — which model and provider each skill uses, billing mode, test-first policy, peer-audit policy, deliberation rounds, and the session cost governor. Use when the user asks to configure, reconfigure, or inspect the bundle, to change which model does which work, to set budgets or billing mode, to turn TDD enforcement on or off, or to enable the cost governor.
---

# Configure the collaboration bundle

One configuration surface, one editor. Skills read resolved values from it and
never name a model, provider, or budget directly.

Installing this skill never activates anything. Read the current state before
proposing a change, and change only what the user asked for.

## Where configuration lives

| File | Owns | Scope |
| --- | --- | --- |
| `~/.config/codex-claude-skills/preferences.json` | everything below | the operator, all repositories |
| `.codex-claude-skills.json` | narrowing overrides only | one repository |
| `.review-hooks.conf` | the optional review gate | one repository |
| `~/.claude/settings.json` (or project settings) | the governor hook registration | chosen at enable time |

Start from [preferences.example.json](../../../preferences.example.json). Copy
it, never edit it in place:

```bash
mkdir -p ~/.config/codex-claude-skills
cp preferences.example.json ~/.config/codex-claude-skills/preferences.json
```

Repository policy may **tighten** a spend control and never loosen one. It may
lower a budget or restrict which providers a skill may use; it may not raise a
budget or redirect work to a more expensive provider. Nothing checked into a
repository should be able to authorize spending against a personal account.
Process policy is the reverse: a repository may require a stricter test or
audit policy than the operator's own preference.

## The settings groups

**`providers`** — per provider: `billing` (`api`, `plan`, or `unknown`), a
default `model`, and `effort`. Billing is declared, never guessed: under a plan
the reported cost is an API-equivalent shown for scale and sets no threshold,
because the operator is not charged per token.

**`skills`** — per-skill overrides of provider, model, effort, and sandbox
mode. Model belongs here as well as on the provider, because "Opus 5 for coding,
Fable 5 for the frontend" is two models on the *same* provider. An unset field
walks skill → provider → environment default and is never invented.

**`testPolicy`** — `required` (default), `offer`, or `off`. Controls whether
code-authoring skills must write the failing test before the implementation.
Same three states as `peerAudit`, deliberately.

**`peerAudit`** — `required`, `offer`, or `off`, for the reciprocal review a
model gets on the other's work.

**`deliberation`** — `maxRounds`, `sessionPolicy`, and which model authors
versus reviews an architecture artifact.

**`session`** — cost governor thresholds: `maxCacheRebuilds`,
`maxContextTokens`, `maxCostUsd` (API billing only), `driftThreshold`,
`minTurnsBeforeDrift`.

## Changing configuration

Read first, then edit only the requested keys, preserving the rest:

```bash
cat ~/.config/codex-claude-skills/preferences.json
python3 -m json.tool ~/.config/codex-claude-skills/preferences.json
```

Report the file changed, the keys changed, and their before and after values.

## The session cost governor

The governor is a hook, so it lives in Claude Code settings rather than in
preferences. It has its own guided configurator:

```bash
python3 .claude/skills/collab-config/scripts/configure_session_governor.py
```

The menu asks scope (user, project, or project-local), which events to watch,
and billing mode, each with a default. Every answer is also a flag. With no
action flag and no terminal it refuses rather than choosing, so it never
activates anything on its own.

To report a session's cost without changing configuration:

```bash
python3 .claude/skills/collab-config/scripts/session_governor.py --transcript <path> --billing plan
```

## Keeping the listing cheap

Every installed skill's description sits in context on every turn. If this
skill is only ever invoked by name, it can be hidden from the model while
`/collab-config` keeps working, using `skillOverrides` in settings:

```json
{ "skillOverrides": { "collab-config": "user-invocable-only" } }
```

## Verify

```bash
python3 -m json.tool ~/.config/codex-claude-skills/preferences.json >/dev/null
./doctor.sh --repo "$PWD"
```
