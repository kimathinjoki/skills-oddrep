---
name: route-codex-subagents
description: Route explicitly requested subagent or parallel-agent work through bounded, cost-aware roles. Use when the user asks to spawn, delegate to, or run subagents; when an applicable AGENTS.md or skill requires internal delegation; or when resuming an existing multi-agent workflow. Permanent alias for the `route-subagents` skill.
---

# Route Codex Subagents (alias)

This is a permanent alias. The skill lives at
`.agents/skills/route-subagents/SKILL.md` — read that file and follow it. Its
subagent ledger and task-packet template live beside it, under
`.agents/skills/route-subagents/`.

Nothing else here is authoritative. Do not act on this file alone.

## Why the name moved

This skill already lives in the Codex tree, so `codex` in its name said
nothing the location did not, and it became actively wrong once the
orchestrator and worker roles it routes became configurable — the same
bounded fan-out policy applies whichever model fills them.

`route-subagents` is the name that stays true under any routing. This alias
stays forever so existing habits, docs, and `preferences.json` files keep
working — the resolver treats both names as one skill, so a per-skill override
written against either name applies to both.
