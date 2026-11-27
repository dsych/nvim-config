---
name: astra-rewrite
description: Produce polished technical prose in three steps - the agent writes a first draft, the latest GPT Astra model rewrites it with the technical-writing skill at xhigh thinking, and the agent fact-checks the rewrite before using it. Use when another skill asks for it (cr-description, agent-review-sessions), or when asked to polish a CR description, review comment or similar text with Astra.
---

# Astra rewrite

Turn a draft into text that is both well written and correct, in three steps: you write
the first draft, the latest GPT Astra model rewrites it to the `technical-writing`
standard, and you fact-check the rewrite. You stay responsible for accuracy throughout;
Astra only improves the wording.

## What the caller supplies

Settle three things before you start. A calling skill names them; when the user asks
directly, decide them yourself and say what you chose.

- **Source of truth** — what the text's claims are checked against (a diff, a file, what
  you observed this session).
- **House rules** — the caller's content rules. They win over the technical-writing
  skill where the two conflict (e.g. required section headings, or naming code symbols).
- **Frozen items** — what the rewrite must reproduce exactly: identifiers, links,
  commands, numbers, quoted code, results.

## Step 1 — Write the first draft yourself

Write a complete draft. Every fact the final text needs must already be in it, because
Astra may not add any.

For several short texts with one purpose (a batch of review comments), put them in one
draft, each under a stable label, and hand off once.

## Step 2 — Hand the draft to GPT Astra

Read `~/.pi/agent/skills/subagent/SKILL.md` and follow its research-mode workflow, with
two overrides:

- **Model:** the latest GPT Astra. Do not hardcode a version; resolve it at spawn time
  and keep the `subagent` skill's empty-model abort:
  ```bash
  SUBAGENT_MODEL="$(pi --list-models 2>&1 | awk '$1 == "amazon-bedrock" {print $2}' \
    | rg '^us\.openai\.gpt-[0-9.]+-astra$' | sort -V | tail -1)"
  ```
- **Thinking level:** add `--thinking xhigh` to the spawn command.

The `task.md` must:

- contain the full draft, with its labels if it holds several texts;
- tell the subagent to read `~/.pi/agent/skills/technical-writing/SKILL.md` first and
  rewrite the draft to that standard;
- list the house rules and state that they win over the technical-writing skill where
  they conflict;
- list the frozen items and forbid adding, dropping or changing facts. Where a statement
  is unclear, the subagent keeps it and flags it instead of guessing;
- ask for the rewritten text as the only output, with the same labels in the same order,
  followed by any flagged questions.

The hand-off writes only the `subagent` skill's scratch files (`.pi/tmp/<task_id>/` and
its config directory).

If the subagent fails or returns nothing, do not substitute another model. Tell the user
and use your first draft, saying it was not rewritten.

## Step 3 — Fact-check the rewrite

You own the accuracy of the final text, not the subagent. A rewrite can turn a hedged
statement into a confident wrong one. Check the rewrite against the source of truth, not
only against your first draft:

- Every statement is supported by the source of truth. Correct or delete any that is not.
- Every frozen item is identical to the draft.
- Nothing the reader needs was dropped. Restore it if so.
- The house rules still hold.
- In a labelled batch, every text is present, and none were merged or reordered.

Answer Astra's flagged questions yourself from the source of truth. Fix problems by
editing the text; do not send it back for another rewrite.

Then use the text as the caller says (print it, post it).
