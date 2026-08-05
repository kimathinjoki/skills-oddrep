---
name: codex-computer-use
description: Prepare and delegate tightly scoped GUI, browser, screenshot, simulator, desktop-app, and visual QA tasks to a peer agent with computer-use capability. Use when a task requires seeing or operating a rendered interface rather than only editing files. Permanent alias for the `computer-use` skill.
---

# Codex Computer Use (alias)

This is a permanent alias. The skill lives at
`.claude/skills/computer-use/SKILL.md` — read that file and follow it.

Nothing else here is authoritative. Do not act on this file alone.

## Why the name moved

The work is defined by its role, `computer-use`, not by which vendor runs it.
That role is configurable: `collab-config` can point it at any provider, and
once it points somewhere other than Codex, a name containing `codex` describes
something that is no longer happening.

`computer-use` is the name that stays true under any routing. This alias stays
forever so existing habits, docs, and `preferences.json` files keep working —
the resolver treats both names as one skill, so a per-skill override written
against either name applies to both.
