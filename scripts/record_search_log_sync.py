#!/usr/bin/env python3
"""Keep ``research/daily-guides/record-search-log.json`` on a dedicated branch so it survives 0-article days.

The player-record search log (which games were searched, with how many records) must persist even on days that produce
no article and therefore no pull request. It lives on its own branch, ``claude/record-search-log`` (a ``claude/`` branch,
which the cloud Routine may push to), never on ``main``: a day's search result is not a change to the site.

    python scripts/record_search_log_sync.py pull               # start of a run: write the branch's log into the working tree
    python scripts/record_search_log_sync.py push --date D      # end of a run (also on 0-article days): merge presearch.json, commit to the branch, push

``push`` uses git plumbing (hash-object / mktree / commit-tree), so it never touches the working tree, the index or the
checked-out branch. It pushes a fast-forward only - never ``--force`` - and refuses to write over an unreadable log
(see ``daily_guide_triage.update_record_log``). The local copy is git-ignored so a daily-guide commit cannot pick it up.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import daily_guide_triage as tri  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BRANCH = "claude/record-search-log"
FILE_IN_BRANCH = "record-search-log.json"
REMOTE = "origin"
JST = timezone(timedelta(hours=9))


def _git(root: Path, *args: str, input: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, input=input, capture_output=True, check=check)


def _remote_tip(root: Path) -> str | None:
    """Fetch the log branch; the commit it points to, or None when the branch does not exist yet."""
    fetched = _git(root, "fetch", "--quiet", REMOTE, f"+refs/heads/{BRANCH}:refs/remotes/{REMOTE}/{BRANCH}", check=False)
    if fetched.returncode != 0:
        listed = _git(root, "ls-remote", "--heads", REMOTE, BRANCH, check=False)
        if listed.returncode == 0 and not listed.stdout.strip():
            return None                      # branch genuinely absent
        raise RuntimeError(f"cannot fetch {REMOTE}/{BRANCH}: {fetched.stderr.decode('utf-8', 'replace').strip()}")
    return _git(root, "rev-parse", f"refs/remotes/{REMOTE}/{BRANCH}").stdout.decode().strip()


def pull(root: Path = ROOT) -> str:
    tip = _remote_tip(root)
    if tip is None:
        return "no log branch yet (first run): starting with an empty log"
    blob = _git(root, "show", f"{tip}:{FILE_IN_BRANCH}", check=False)
    if blob.returncode != 0:
        raise RuntimeError(f"{BRANCH} has no {FILE_IN_BRANCH}")
    path = root / tri.RECORD_LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_bytes(blob.stdout)
    tmp.replace(path)
    return f"pulled {FILE_IN_BRANCH} from {BRANCH} ({tip[:7]})"


def push(date: str, root: Path = ROOT) -> str:
    tip = _remote_tip(root)                  # remote state first: the merge must start from what is published
    if tip is not None:
        blob = _git(root, "show", f"{tip}:{FILE_IN_BRANCH}", check=False)
        if blob.returncode == 0:
            path = root / tri.RECORD_LOG
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob.stdout)
    merged = tri.update_record_log(date, root)     # raises RecordLogError on an unreadable log: nothing is pushed
    if not merged["merged"]:
        return f"nothing to record for {date} (no valid presearch.json results; rejected={merged['rejected']})"
    data = (root / tri.RECORD_LOG).read_bytes()
    blob_sha = _git(root, "hash-object", "-w", "--stdin", input=data).stdout.decode().strip()
    tree = _git(root, "mktree", input=f"100644 blob {blob_sha}\t{FILE_IN_BRANCH}\n".encode()).stdout.decode().strip()
    cmd = ["commit-tree", tree, "-m", f"record-search-log: {date} ({merged['merged']} games)"]
    if tip:
        cmd += ["-p", tip]
    commit = _git(root, *cmd).stdout.decode().strip()
    pushed = _git(root, "push", "--quiet", REMOTE, f"{commit}:refs/heads/{BRANCH}", check=False)   # fast-forward only, never --force
    if pushed.returncode != 0:
        raise RuntimeError(f"push to {BRANCH} refused: {pushed.stderr.decode('utf-8', 'replace').strip()}")
    return f"pushed {merged['merged']} games for {date} to {BRANCH} ({commit[:7]})"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pull")
    p = sub.add_parser("push")
    p.add_argument("--date", default=datetime.now(JST).date().isoformat())
    args = ap.parse_args(argv)
    try:
        print(pull(ROOT) if args.cmd == "pull" else push(args.date, ROOT))
    except (RuntimeError, tri.RecordLogError, subprocess.CalledProcessError) as exc:
        print(f"record-search-log: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
