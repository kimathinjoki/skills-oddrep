---
name: session-handoff
description: Write a durable handoff so work can continue in a fresh session, and end the current one cleanly. Use when a session has grown long or expensive, when the cost governor recommends a handoff, when switching to an unrelated task, or when the user asks to wrap up, save state, hand off, or start fresh without losing context.
---

# Session handoff

Write the state of the current work into the repository, so the next session
starts from a record instead of from a re-read of everything that came before.

## Why this ends the session rather than continuing it

Every request re-sends the whole conversation, and the cached prefix bills at
read rate on every turn. Cumulative read cost is therefore roughly
`turns × context`, and context itself grows with turns — so cost rises with the
square of session length. Handing off early saves superlinearly more than
handing off late. A session that has also drifted onto different files is
paying that price to carry context it is no longer using.

## Start here (the activation prompt)

Put this at the **top** of the file, before anything else. A handoff whose
reader has to work out how to resume it has not finished the job, and the next
session should not have to read the whole document to begin.

```markdown
## Start here

### Activation prompt

Paste this into a fresh session:

```text
Read plans/agent-handoffs/<task-slug>.md and continue that work.

Do not re-read the repository to rebuild context — the "Confirmed facts"
section exists so you do not repeat that work. Start by reporting the open
queues and the recommended next item, then wait for me to choose. If I tell
you to proceed, take exactly one item and follow the test-first contract.
```
```

Two prompts, not one. The activation prompt above resumes the handoff and lets
the operator pick. The `### Exact next prompt` near the bottom is scoped to one
specific item for when the choice is already made. Write both.

## Write the backlog

Create or update:

```text
plans/agent-handoffs/<task-slug>.md
```

Use the existing template at
[delegation-backlog-template.md](../../../.agents/skills/delegate-frontend-to-claude/references/delegation-backlog-template.md).
Do not invent a format. This is the same artifact the delegation runner
validates, which is what makes a cost-driven handoff and a model-to-model
handoff interchangeable — the same file, the same validator, the same resume
path.

The runner refuses a backlog that is missing any of these markers, so include
all of them:

```text
Status:
Next owner:
## Codex queue
## Claude queue
## Codex return queue
## Resume instructions
### Exact next prompt
```

It also requires at least one open task written as a stable-id checkbox:

```text
- [ ] `C-1` Verify the migration against a seeded database
```

## What to record

Write for someone who did not watch any of this happen:

- the original task, and what actually changed about it;
- exact changed paths, and which are committed versus still dirty;
- commands run and their real outcomes — failures stated as failures;
- decisions taken and the reasoning that is not recoverable from the diff;
- open questions and what is blocked on whom;
- the next owner;
- an exact next prompt that a fresh session can act on without re-reading this
  one.

The resume prompt is the part that earns the handoff. If it needs the previous
session's context to make sense, it is not finished.

## Verify before claiming it is done

Run the same validation the runner will:

```bash
grep -c '^- \[ \] `[^`]*` ' plans/agent-handoffs/<task-slug>.md
for m in "Status:" "Next owner:" "## Codex queue" "## Claude queue" \
         "## Codex return queue" "## Resume instructions" \
         "### Exact next prompt"; do
  grep -Fq "$m" plans/agent-handoffs/<task-slug>.md || echo "MISSING: $m"
done
```

Also run `git status --short` and record the real state. A handoff that claims
a clean tree over a dirty one sends the next session a false starting point.

## Then stop

Tell the user the file path, the next owner, and the exact resume prompt, and
say plainly that the remaining work belongs to a fresh session. Do not begin
that work. Continuing after writing a handoff spends exactly the context the
handoff exists to avoid.
