---
name: delegate-frontend-to-claude
description: Keep backend implementation and integration under this session's ownership while delegating a bounded frontend slice to a peer CLI through a durable, bidirectional backlog. Use for full-stack work where one model owns APIs, SQL, migrations, and backend contracts and the other owns web UI; when a handoff must survive token or execution outages; or when the user asks either model to resume a prior delegation. Permanent alias for the `frontend` skill.
---

# Delegate Frontend to Claude (alias)

This is a permanent alias. The skill lives at
`.agents/skills/frontend/SKILL.md` — read that file and follow it. Its
scripts and reference templates live beside it, under
`.agents/skills/frontend/`.

Nothing else here is authoritative. Do not act on this file alone.

## Why the name moved

The work is defined by its role, `frontend-implement`, not by which vendor
runs it. That role is configurable: `collab-config` can point it at any
provider, and once it points somewhere other than Claude, a name ending in
`-to-claude` describes something that is no longer happening.

`frontend` is the name that stays true under any routing. This alias stays
forever so existing habits, docs, and `preferences.json` files keep working —
the resolver treats both names as one skill, so a per-skill override written
against either name applies to both.
