#!/usr/bin/env python3
"""Interact with agent-review.nvim local review sessions from an agent.

Subcommands:
  find     Locate the Neovim instance that has a review open (by review dir or project root).
  show     Summarize a review: annotations, who started them, severities, sent/resolved state, and
           the agent's lines the plugin did not add (given back with the next send).
  reply    Append one reply line to the review's replies.jsonl (the agent's only write channel).
  add      Start threads of the agent's own: append one comment line per item to replies.jsonl,
           after checking each the way the plugin will (the file exists, it has the lines, the
           severity is known). The plugin adds them as the agent's annotations, live or when the
           review next opens; with a Neovim open on the review, waits until review.json has them.

Run with --help on any subcommand for its arguments. Python 3.9+; `nvim` on PATH for find (and
for add to confirm the comments were taken in).
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
import time
from pathlib import Path

SEVERITIES = ("blocking", "issue", "suggestion", "nit", "question")

LUA_STATUS = (
    'luaeval("(function() local ok, r = pcall(require, \\"agent-review.review\\"); '
    'if not ok then return \\"\\" end; local s = r.status(); '
    's.count = require(\\"agent-review.store\\").count(); s.cwd = vim.fn.getcwd(); '
    'return vim.json.encode(s) end)()")'
)

# reads the reply file now, rather than when its watcher fires: a reply file made after the review opened is not
# watched until the tree opens or a send
LUA_READ = 'luaeval("#require(\\"agent-review\\").read_replies()")'


def _sockets() -> list[str]:
    runtime = os.environ.get("XDG_RUNTIME_DIR") or ""
    tmp = os.environ.get("TMPDIR") or "/tmp"
    user = os.environ.get("USER", "")
    patterns = [
        f"{runtime}/nvim.*" if runtime else "",
        f"{tmp}/nvim.{user}/*/nvim.*",
        f"/tmp/nvim.{user}/*/nvim.*",
        f"{tmp}/nvim*/0",  # older Neovim layout
    ]
    found: list[str] = []
    for pattern in filter(None, patterns):
        for path in glob.glob(pattern):
            if path not in found and os.path.exists(path):
                found.append(path)
    return found


def _remote_expr(socket: str, expr: str, timeout: float = 5.0) -> str | None:
    try:
        proc = subprocess.run(
            ["nvim", "--server", socket, "--remote-expr", expr],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _instances() -> list[dict]:
    """Every reachable Neovim with agent-review loaded, with its open review's status."""
    result = []
    for socket in _sockets():
        out = _remote_expr(socket, LUA_STATUS)
        if not out:
            continue
        try:
            status = json.loads(out)
        except json.JSONDecodeError:
            continue
        status["socket"] = socket
        result.append(status)
    return result


def _real(path: str | None) -> str | None:
    return os.path.realpath(path) if path else None


def _find(review_dir: str | None, project: str | None) -> list[dict]:
    want_dir, want_root = _real(review_dir), _real(project)
    matches = []
    for inst in _instances():
        if want_dir and _real(inst.get("dir")) == want_dir:
            matches.append(inst)
        elif not want_dir and want_root and _real(inst.get("root")) == want_root:
            matches.append(inst)
    return matches


def _review_dir_from(args: argparse.Namespace) -> Path:
    if args.review_dir:
        return Path(args.review_dir).resolve()
    if args.feedback:
        data = json.loads(Path(args.feedback).read_text())
        return Path(data["replyFile"]).resolve().parent
    root = Path(args.project or os.getcwd()).resolve()
    last = root / ".nvim" / "reviews" / "last"
    if last.exists():
        return last.parent / last.read_text().strip()
    # a review the plugin has not saved yet, or one kept outside the project: the live Neovim knows where
    for inst in _find(None, str(root)):
        if inst.get("dir"):
            return Path(inst["dir"])
    sys.exit(f"{root} has no review yet, and no Neovim has one open there: pass --review-dir or --feedback")


def _project_root(args: argparse.Namespace, review_dir: Path) -> Path:
    """The project the review's file paths are relative to."""
    if args.project:
        return Path(args.project).resolve()
    if args.feedback:
        root = json.loads(Path(args.feedback).read_text()).get("projectRoot")
        if root:
            return Path(root).resolve()
    reviews = review_dir.parent  # <project>/.nvim/reviews, or <state>/agent-review/projects/<root>/reviews
    if reviews.parent.name == ".nvim":
        return reviews.parent.parent
    if "%" in reviews.parent.name:  # a project Neovim cannot write to: its path, "/" as "%"
        return Path(reviews.parent.name.replace("%", "/"))
    sys.exit(f"cannot tell the project of {review_dir}: pass --project")


def _add_review_args(p: argparse.ArgumentParser) -> None:
    g = p.add_mutually_exclusive_group()
    g.add_argument("--review-dir", help="<project>/.nvim/reviews/<id>")
    g.add_argument("--feedback", help="an agent-feedback-*.json file; its replyFile names the review")
    g.add_argument("--project", help="project root; uses .nvim/reviews/last (default: cwd)")


def _check_severity(severity: str | None, what: str) -> str | None:
    if severity is None:
        return None
    if severity not in SEVERITIES:
        sys.exit(f"{what}: severity {severity!r} is not one of {', '.join(SEVERITIES)}")
    return severity


def _append(review_dir: Path, lines: list[dict]) -> Path:
    """Append the lines to the reply file in one write, so the plugin never reads half of them."""
    path = review_dir / "replies.jsonl"
    review_dir.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        fh.write("".join(json.dumps(line) + "\n" for line in lines))
    return path


def cmd_find(args: argparse.Namespace) -> int:
    review_dir = _review_dir_from(args)
    matches = _find(str(review_dir), None)
    print(json.dumps({"review_dir": str(review_dir), "instances": matches}, indent=1))
    return 0 if matches else 1


def _pending_rejected(data: dict) -> tuple[list[dict], int]:
    """The agent's lines the plugin did not add since the last send, as review.json keeps them (at most 20, each
    cut to 1000 characters ending with an ellipsis), and how many more it only counted."""
    return data.get("rejected") or [], data.get("rejected_more") or 0


def _is_line(kept: str, line: str) -> bool:
    """Whether `kept`, a rejected line as review.json keeps it, is `line`, maybe cut."""
    if kept == line:
        return True
    return kept.endswith("\u2026") and len(kept) > 1 and line.startswith(kept[:-1])


def cmd_show(args: argparse.Namespace) -> int:
    review_dir = _review_dir_from(args)
    data = json.loads((review_dir / "review.json").read_text())
    for a in data["store"]["annotations"]:
        first = (a.get("comment") or "").splitlines()[0][:100] if a.get("comment") else ""
        flags = ",".join(f for f, on in (("sent", a.get("sent")), ("resolved", a.get("resolved"))) if on)
        who = a.get("author") or "user"
        if a.get("severity"):
            who += f" {a['severity']}"
        print(
            f"#{a['id']} {a['file']}:{a['start_line']}-{a['end_line']} {who} [{flags}] "
            f"replies={len(a['replies'])} :: {first}"
        )
    rejected, more = _pending_rejected(data)
    if rejected or more:
        print(
            f"{len(rejected) + more} line(s) of the reply file were not added; the next send gives them back. "
            "Append a corrected line for each:"
        )
        for entry in rejected:
            print(f"  - {entry.get('reason')} :: {entry.get('line', '')[:160]}")
        if more:
            print(f"  (+{more} more, not listed)")
    return 0


def cmd_reply(args: argparse.Namespace) -> int:
    review_dir = _review_dir_from(args)
    text = Path(args.text_file).read_text() if args.text_file else args.text
    if not text or not text.strip():
        sys.exit("give --text or --text-file, not empty")
    line = {"annotation": args.annotation, "text": text}
    if args.reply_to is not None:
        line["replyTo"] = args.reply_to
    severity = _check_severity(args.severity, "reply")
    if severity:
        line["severity"] = severity
    path = _append(review_dir, [line])
    print(f"appended reply to annotation {args.annotation} in {path}")
    # a Neovim with the review open adds it now: it says so there, or why it cannot
    for inst in _find(str(review_dir), None):
        _remote_expr(inst["socket"], LUA_READ, timeout=10)
    return 0


def _line_count(path: Path) -> int:
    """How many lines the plugin sees in the file: a last line without a newline counts."""
    data = path.read_bytes()
    return data.count(b"\n") + (1 if data and not data.endswith(b"\n") else 0)


def _annotation_path(path: Path, root: Path) -> str:
    """The name the plugin gives the file: relative to the project when in it, its directory resolved."""
    full = os.path.join(os.path.realpath(path.parent), path.name)
    prefix = str(root) + "/"
    return full[len(prefix) :] if full.startswith(prefix) else full


def _comment_lines(items: list[dict], root: Path) -> list[dict]:
    """The comment line of each item, checked as the plugin checks it; exits on the first bad one."""
    lines = []
    for i, it in enumerate(items):
        what = f"item {i}"
        file = it.get("file")
        if not isinstance(file, str) or not file.strip():
            sys.exit(f"{what}: no file")
        start = it.get("startLine", it.get("start_line", it.get("start")))
        end = it.get("endLine", it.get("end_line", it.get("end", start)))
        if not isinstance(start, int) or not isinstance(end, int) or not 1 <= start <= end:
            sys.exit(f"{what}: lines {start}-{end} are not 1 <= start <= end")
        text = it.get("text", it.get("comment"))
        if not isinstance(text, str) or not text.strip():
            sys.exit(f"{what}: no text")
        path = Path(file) if os.path.isabs(file) else root / file
        if not path.exists():
            sys.exit(f"{what}: there is no file {file} in {root}")
        if not path.is_file():
            sys.exit(f"{what}: {file} is not a file")
        count = _line_count(path)
        if end > count:
            sys.exit(f"{what}: {file} has {count} lines, so it has no line {end}")
        line = {"file": file, "startLine": start, "endLine": end, "text": text}
        severity = _check_severity(it.get("severity"), what)
        if severity:
            line["severity"] = severity
        if it.get("content") is not None:
            line["content"] = it["content"]
        lines.append(line)
    return lines


def _agent_threads(review_dir: Path) -> list[dict]:
    try:
        data = json.loads((review_dir / "review.json").read_text())
    except (OSError, json.JSONDecodeError):
        return []
    return [a for a in data.get("store", {}).get("annotations", []) if a.get("author") == "agent"]


def _thread_key(line: dict, root: Path) -> tuple:
    """What the annotation the plugin makes of a comment line holds: its file, lines and comment."""
    path = Path(line["file"]) if os.path.isabs(line["file"]) else root / line["file"]
    return (_annotation_path(path, root), line["startLine"], line["endLine"], line["text"].rstrip())


def _annotation_key(a: dict) -> tuple:
    return (a["file"], a["start_line"], a["end_line"], a.get("comment"))


def cmd_add(args: argparse.Namespace) -> int:
    review_dir = _review_dir_from(args)
    root = _project_root(args, review_dir)
    if args.json:
        items = json.loads(Path(args.json).read_text())
        if not isinstance(items, list):
            sys.exit("--json must hold a JSON array")
    else:
        if not args.file or args.start is None:
            sys.exit("give --json, or --file and --start with --text or --text-file")
        text = Path(args.text_file).read_text() if args.text_file else args.text
        items = [{"file": args.file, "startLine": args.start, "endLine": args.end or args.start, "text": text}]
        if args.severity:
            items[0]["severity"] = args.severity
    lines = _comment_lines(items, root)
    before = _agent_threads(review_dir)
    path = _append(review_dir, lines)
    print(f"appended {len(lines)} comment line(s) to {path}")

    live = _find(str(review_dir), None)
    if not live:
        print("no Neovim has this review open: the plugin adds the comments when the review next opens")
        return 0
    for inst in live:
        _remote_expr(inst["socket"], LUA_READ, timeout=10)
    # the plugin takes the lines in within a moment, and saves review.json: each line is an annotation more with
    # its file, lines and comment than there were before
    wanted: dict[tuple, int] = {}
    for line in lines:
        key = _thread_key(line, root)
        wanted[key] = wanted.get(key, 0) + 1
    had = [_annotation_key(a) for a in before]
    deadline = time.monotonic() + args.wait
    while True:
        ids, missing = [], 0
        after = _agent_threads(review_dir)
        for key, count in wanted.items():
            new = [a["id"] for a in after if _annotation_key(a) == key][had.count(key) :]
            ids.extend(new[:count])
            missing += max(0, count - len(new))
        if not missing or time.monotonic() > deadline:
            break
        time.sleep(0.2)
    if missing:
        # the plugin keeps each line it did not add in review.json, with why, until the next send gives it back
        try:
            rejected, _ = _pending_rejected(json.loads((review_dir / "review.json").read_text()))
        except (OSError, json.JSONDecodeError):
            rejected = []
        reasons = []
        for line in lines:
            text = json.dumps(line)
            for entry in rejected:
                if _is_line(entry.get("line", ""), text):
                    reasons.append(f"{line['file']}:{line['startLine']}-{line['endLine']}: {entry.get('reason')}")
                    break
        if reasons:
            print("the plugin did not add:\n  " + "\n  ".join(reasons), file=sys.stderr)
            print("fix each and add it again: a rejected line is never retried", file=sys.stderr)
        else:
            print(
                f"{missing} comment(s) are not in review.json after {args.wait}s: the plugin may still be reading "
                "them, or be too old to take comments (it reports 'not a reply')",
                file=sys.stderr,
            )
        return 2
    print(f"the plugin added them as annotations {sorted(ids)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("find", help="locate the Neovim that has the review open")
    _add_review_args(p)
    p.set_defaults(fn=cmd_find)

    p = sub.add_parser("show", help="summarize a review's annotations")
    _add_review_args(p)
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("reply", help="append one reply to replies.jsonl")
    _add_review_args(p)
    p.add_argument("--annotation", type=int, required=True)
    p.add_argument("--reply-to", type=int, help="id of the reply being answered (from the feedback file)")
    p.add_argument("--severity", help=f"optional: {', '.join(SEVERITIES)}")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--text")
    g.add_argument("--text-file", help="file holding the reply text (markdown)")
    p.set_defaults(fn=cmd_reply)

    p = sub.add_parser("add", help="start threads of the agent's own: append comment lines to replies.jsonl")
    _add_review_args(p)
    p.add_argument(
        "--json",
        help='JSON array of {"file", "startLine", "endLine"?, "text", "severity"?, "content"?}; file is relative '
        "to the project root; endLine defaults to startLine; content defaults to the lines on disk",
    )
    p.add_argument("--file", help="one comment: the file, relative to the project root")
    p.add_argument("--start", type=int, help="one comment: its first line")
    p.add_argument("--end", type=int, help="one comment: its last line (default: --start)")
    p.add_argument("--severity", help=f"one comment: optional, {', '.join(SEVERITIES)}")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--text", help="one comment: its text (markdown)")
    g.add_argument("--text-file", help="one comment: a file holding its text")
    p.add_argument("--wait", type=float, default=3.0, help="seconds to wait for a live Neovim to take them in")
    p.set_defaults(fn=cmd_add)

    args = parser.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
