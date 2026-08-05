---
name: collab-config
description: View or change how this collaboration bundle is configured from Codex — which model and provider each skill uses, billing mode, test-first policy, peer-audit policy, deliberation rounds, and the session cost governor. Use when the user asks to configure, reconfigure, or inspect the bundle, to change which model does which work, to set budgets or billing mode, to turn TDD enforcement on or off, or to enable the cost governor.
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

The governor reads **Claude Code** session transcripts and registers a
**Claude Code** hook. It does not instrument Codex sessions: whether Codex
exposes an equivalent transcript or hook surface has **not been confirmed**, so
this bundle does not claim it. Configuring the governor from Codex therefore
configures Claude's sessions, which is useful in a repository where both run.

Extending it to Codex needs two confirmed facts first: where Codex persists a
session transcript with per-turn token usage, and whether Codex can run a
command before each turn. Confirm both before writing any of it.

```bash
python3 .agents/skills/collab-config/scripts/configure_session_governor.py
```

## Keeping the listing cheap

Every installed skill's description sits in context on every turn. If this
skill is only ever invoked by name, it can be hidden from the model while
`$collab-config` keeps working, using `skillOverrides` in settings:

```json
{ "skillOverrides": { "collab-config": "user-invocable-only" } }
```

## Verify

```bash
python3 -m json.tool ~/.config/codex-claude-skills/preferences.json >/dev/null
./doctor.sh --repo "$PWD"
```
