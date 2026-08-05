---
name: codex-review
description: Run a deliberately adversarial peer review of code, diffs, plans, or implementations. Use before committing or opening a PR, after Claude authors non-trivial frontend code, before accepting a peer-generated patch, or whenever the user asks for a strict review, audit, second opinion, bug hunt, or risk assessment. Permanent alias for the `peer-review` skill.
---

# Codex Review (alias)

This is a permanent alias. The skill lives at
`.claude/skills/peer-review/SKILL.md` — read that file and follow it.

Nothing else here is authoritative. Do not act on this file alone.

## Why the name moved

The work is defined by its role, `adversarial-review`, not by which vendor
runs it. That role is configurable: `collab-config` can point it at any
provider, and once it points somewhere other than Codex, a name containing
`codex` describes something that is no longer happening.

`peer-review` is the name that stays true under any routing. It is distinct
from `deliberate-with-peer`, whose role is `peer`: this skill attacks a change
to find defects, while that one reconciles two models' opinions on a decision.

This alias stays forever so existing habits, docs, and `preferences.json` files
keep working — the resolver treats both names as one skill, so a per-skill
override written against either name applies to both.
