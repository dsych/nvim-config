---
name: agent-review-sessions
description: Read, answer and add to agent-review.nvim local review sessions — the per-project review state Neovim keeps under <project>/.nvim/reviews/<id>/ (review.json, replies.jsonl, agent-feedback-*.json). Use when a message says "Read the code review feedback in …/agent-feedback-*.json and address each item, replying as the file explains"; when asked to reply to local review comments/annotations, post findings or proposed comments "as annotations in the local review", start review threads of your own on lines of code, mark comments blocking/issue/suggestion/nit/question, read what the user annotated, or check which review is open. Covers the feedback-file schema (author, severity, new flags, reply threads, replyTo, rejected/rejectedMore — the agent's own lines the plugin did not add, given back to correct), the invitation a send of an empty review carries (review the changes yourself and start threads), the append-only reply file the agent writes replies and comment lines (agent-started threads) to, how the plugin checks and rejects lines, and the pitfalls (fixed line numbers, append-only reply file, rejected lines are never retried). Ships scripts/review_session.py (find, show, reply, add).
---

# agent-review.nvim local review sessions

agent-review.nvim lets the user annotate lines in Neovim and send them to an agent's tmux
pane. The agent writes back through one append-only reply file: replies to the user's
threads, and comments of its own that start new threads. This skill covers both.

Helper: `scripts/review_session.py` (in this skill's directory; Python 3.9+, `nvim` on
PATH to talk to a running Neovim). Every subcommand takes one of
`--review-dir <project>/.nvim/reviews/<id>`, `--feedback <agent-feedback-*.json>` or
`--project <root>` (default: cwd, review named in `.nvim/reviews/last`, else the review a
running Neovim has open there).

## Layout

```
<project>/.nvim/reviews/        <project> = nearest dir with .git above Neovim's cwd
  last                          id of the review opened last
  <id>/                         e.g. 20261124-215742
    review.json                 annotations + threads; the plugin rewrites it on every change
    replies.jsonl               the agent's replies and comments, one JSON object per line (append-only)
    agent-feedback-<ts>.json    what each send gave the agent
```

A project Neovim cannot write to keeps its reviews in `stdpath("state")/agent-review/projects/`
instead; trust the paths in the feedback file over this layout.

Never edit `review.json`: a running Neovim holds the review in memory and its next save
overwrites the file. `replies.jsonl` is the agent's only write channel.

## 1. Answering feedback (user → agent)

The trigger message names a feedback file. Read it; it holds:

- `instruction` — follow it; it repeats the reply rules below.
- `replyFile` — the review's `replies.jsonl`; its directory is the review.
- `projectRoot` — `file` paths are relative to it.
- `annotations[]` — `id`, `file`, `startLine`, `endLine`, `content` (the selected
  lines at the time), `feedback` (the comment that starts the thread), `author` (`user`, or
  `agent` for a thread you started: its `feedback` is your own comment), optional `severity`,
  optional `replies` (nested tree, each with `id`, `author` `user`|`agent`, `text`, optional
  `severity`, own `replies`). `"new": true` marks the annotations and replies the agent has
  not seen: address every one of them.
- `rejected` — only when some of your own lines in the reply file were not added since the
  last send: each `{"line", "reason"}`, the line as you wrote it (cut to 1000 characters,
  ending with `…`). Append a corrected line for each; the old one is never retried.
  `rejectedMore` counts the ones past the 20 listed: re-check every line you appended since
  the last send.

**An invitation.** A send of a review that has no threads yet gives an empty `annotations`
(plus any `rejected`), and the `instruction` starts "The user has not commented yet": review the
project's uncommitted changes, or what the user pointed you to, and start a thread on each
thing that needs attention (section 2), worded as section 3 says.

Reply by **appending** one line per reply, never rewriting the file:

```bash
python3 scripts/review_session.py reply --feedback <file> --annotation 3 --text-file /tmp/r.md
python3 scripts/review_session.py reply --feedback <file> --annotation 3 --reply-to 8 --text "Done: …"
python3 scripts/review_session.py reply --feedback <file> --annotation 3 --severity nit --text "…"
```

or, by hand, `json.dumps({"annotation": 3, "replyTo": 8, "text": "…"})` + `"\n"` appended to
`replyFile`. Always build the line with a JSON serializer (multi-line markdown, quotes).
`replyTo` answers a reply rather than the annotation; omit it to answer the annotation.
The plugin watches the file and threads each line in as an `agent` reply. `reply` also asks
a Neovim that has the review open to read the file at once.

Rules:
- Say what you changed, or ask; one reply per point. Mistakes cannot be edited — append a
  correcting reply.
- `content` and line numbers are a snapshot; re-read the file before editing it.
- A reply to a deleted annotation is not added; it comes back in the next `rejected`.

## 2. Starting threads (agent → user)

A line with `file` and `startLine` instead of `annotation` starts a thread of the agent's
own on those lines. It shows in the user's tree as `▾ L10-12 · agent · blocking · <code>`,
with an `[agent: blocking]` marker in the code. The user can reply (`a`), resolve (`R`) or
delete (`D`) it, but not edit it. The agent has its own comments, so they are never marked
"not sent" or "new"; the user's replies to them reach the agent on the next send.

```bash
python3 scripts/review_session.py add --project . --file lua/x.lua --start 10 --end 12 \
  --severity blocking --text-file /tmp/c.md
python3 scripts/review_session.py add --project . --json items.json
python3 scripts/review_session.py show --project .     # verify
```

`items.json` is a JSON array of `{"file", "startLine", "endLine"?, "text", "severity"?, "content"?}`
(`start_line`/`end_line`/`comment` are accepted too). The line it appends, by hand if needed:

```json
{"file": "lua/x.lua", "startLine": 10, "endLine": 12, "text": "This leaks the handle.", "severity": "blocking"}
```

- `file` is relative to the project root (or absolute); `endLine` defaults to `startLine`.
- `content` is the code commented on; it defaults to the file's lines on disk when the
  plugin reads the line. Give it only to keep the code as you saw it.
- `text` is markdown.
- `severity` is optional, on comment and reply lines alike: `blocking`, `issue`, `suggestion`,
  `nit` or `question`. Use it to say how much a point matters; leave it out when none fits.

The plugin **rejects** a comment line whose file does not exist or cannot be read, or does not
have those lines, and a line that is neither a reply nor a comment. Neovim warns the user, and
the next send gives the line back to you in `rejected`, with why. An unknown severity is
dropped (case is ignored), the comment kept. `add` runs the same checks before it appends
anything and exits non-zero naming the problem: fix the item and run it again. With a Neovim
open on the review, `add` then asks it to read the file, and waits (`--wait`, 3 s) until
`review.json` holds the new threads, printing their annotation ids. Exit 2 means the plugin
took none of them in: `add` prints the reason the plugin gave for each line it rejected, or,
with no reason recorded, that the plugin may be too old to take comments (it reports "not a
reply"). With no Neovim open, the lines are added when the review next opens.

`show` lists the review's threads, then the lines of yours that were not added and wait for
the next send, with why. `find` shows which Neovim has the review open, over its server
socket.

## 3. Wording comments with the `astra-rewrite` skill

Run the text of your comments through `~/.pi/agent/skills/astra-rewrite/SKILL.md` before
you append them: every comment that starts a thread (section 2), and any reply that argues
a point. A reply that only reports what you changed, or asks a short question, goes
straight in.

- **One hand-off per round.** Draft all the comments first, label each with its anchor
  (`C1 — lua/x.lua L10-12`), and send them as one draft. Leave the severity out of the
  draft; you set it in the `severity` field when you append the comment.
- **Source of truth:** the code on disk at the lines each comment is anchored to, and the
  change under review.
- **House rules:** one finding per comment; each comment stands alone, since the user
  reads it next to its code and not next to the other comments; it states the problem,
  why it matters and a concrete fix; naming files, functions and symbols is expected.
- **Frozen items:** the labels, file paths, line numbers, identifiers and quoted code.

After the fact check, put each comment's text into `items.json` (or a `--text-file`) and
append it as sections 1 and 2 describe. If the rewrite fails, post your own drafts and say
so in the chat, not in the comments.

## Pitfalls

- Anchor to the lines as they are on disk now; saved line numbers don't follow later edits.
- A rejected line is never retried, even once the file has those lines: append a corrected
  line instead. The plugin keeps at most 20 rejected lines until the next send and only
  counts the rest (`rejectedMore`), so check your lines before appending many.
- A line is added once, by its content: rewriting the file with its old lines adds nothing,
  but appending the same line again adds it again.
- Don't post to a remote code-review tool when asked for the *local* review.
- `replies.jsonl` is append-only and lines are ingested once; never truncate or reorder it.
- One thread per finding, and one reply per point, is easier to read than one huge comment.
