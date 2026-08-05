---
name: codex-implementation
description: Delegate repository implementation, debugging, refactoring, test-writing, and investigation work to a peer coding agent. Use when the user asks Claude Code to have Codex implement or analyze code, when an independent coding agent should produce a patch, or when a complex change benefits from a self-contained execution prompt. Permanent alias for the `implementation` skill.
---

# Codex Implementation (alias)

This is a permanent alias. The skill lives at
`.claude/skills/implementation/SKILL.md` — read that file and follow it.

Nothing else here is authoritative. Do not act on this file alone.

## Why the name moved

The work is defined by its role, `implementer`, not by which vendor runs it.
That role is configurable: `collab-config` can point it at any provider, and
once it points somewhere other than Codex, a name containing `codex` describes
something that is no longer happening.

`implementation` is the name that stays true under any routing. This alias
stays forever so existing habits, docs, and `preferences.json` files keep
working — the resolver treats both names as one skill, so a per-skill override
written against either name applies to both.
