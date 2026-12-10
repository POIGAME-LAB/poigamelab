"""The record-search log lives on its own branch so it survives 0-article days (no PR, nothing committed to main)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import daily_guide_triage as tri  # noqa: E402
import record_search_log_sync as sync  # noqa: E402

DATE = "2026-12-11"


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture(autouse=True)
def _identity(monkeypatch):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(k, v)


def _clone(tmp_path, name, origin):
    work = tmp_path / name
    _git(tmp_path, "clone", "-q", str(origin), str(work))
    return work


@pytest.fixture
def origin(tmp_path):
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    seed = _clone(tmp_path, "seed", bare)
    (seed / "README.md").write_text("x", encoding="utf-8")
    _git(seed, "add", "README.md")
    _git(seed, "commit", "-q", "-m", "init")
    _git(seed, "push", "-q", "origin", "HEAD:main")
    return bare


def _presearch(work, date, games):
    d = work / "research" / "daily-guides" / date
    d.mkdir(parents=True, exist_ok=True)
    (d / "presearch.json").write_text(json.dumps({"results": [
        {"game": g, "queries": [f"{g} ポイ活"], "recordsFound": n, "independentPlayers": min(n, 2)} for g, n in games]}, ensure_ascii=False), encoding="utf-8")


def _branch_log(origin):
    raw = subprocess.run(["git", "--git-dir", str(origin), "show", f"{sync.BRANCH}:{sync.FILE_IN_BRANCH}"], capture_output=True, text=True, check=True).stdout
    return json.loads(raw)["games"]


def test_a_zero_article_day_still_records_its_searches_without_touching_the_working_tree(tmp_path, origin):
    work = _clone(tmp_path, "w1", origin)
    head, branch = _git(work, "rev-parse", "HEAD"), _git(work, "branch", "--show-current")
    _presearch(work, DATE, [("Aaa Game", 0), ("Bbb Game", 3)])
    assert "pushed 2 games" in sync.push(DATE, work)
    games = _branch_log(origin)
    assert {g["game"]: g["recordsFound"] for g in games.values()} == {"Aaa Game": 0, "Bbb Game": 3}
    assert _git(work, "rev-parse", "HEAD") == head and _git(work, "branch", "--show-current") == branch
    assert _git(work, "diff", "--cached", "--name-only") == "" and _git(origin, "rev-parse", "main") == head     # index and main untouched


def test_a_later_run_in_a_fresh_checkout_pulls_then_adds_without_dropping_earlier_games(tmp_path, origin):
    w1 = _clone(tmp_path, "w1", origin)
    _presearch(w1, "2026-12-10", [("Aaa Game", 0)])
    sync.push("2026-12-10", w1)
    w2 = _clone(tmp_path, "w2", origin)                                     # a new cloud sandbox: no local log yet
    assert "pulled" in sync.pull(w2) and (w2 / tri.RECORD_LOG).is_file()
    _presearch(w2, DATE, [("Ccc Game", 2)])
    sync.push(DATE, w2)
    games = _branch_log(origin)
    assert {g["game"] for g in games.values()} == {"Aaa Game", "Ccc Game"}
    assert _git(origin, "rev-list", "--count", sync.BRANCH) == "2"          # history is kept, one commit per day


def test_pull_on_a_missing_branch_is_a_clean_first_run(tmp_path, origin):
    work = _clone(tmp_path, "w1", origin)
    assert "first run" in sync.pull(work) and not (work / tri.RECORD_LOG).exists()


def test_nothing_is_pushed_when_there_are_no_valid_results(tmp_path, origin):
    work = _clone(tmp_path, "w1", origin)
    assert "nothing to record" in sync.push(DATE, work)
    d = work / "research" / "daily-guides" / DATE
    d.mkdir(parents=True)
    (d / "presearch.json").write_text(json.dumps({"results": [{"game": "x"}]}), encoding="utf-8")
    assert "nothing to record" in sync.push(DATE, work)
    assert subprocess.run(["git", "--git-dir", str(origin), "rev-parse", "--verify", sync.BRANCH], capture_output=True).returncode != 0


def test_an_unreadable_log_on_the_branch_is_never_overwritten(tmp_path, origin, capsys):
    w1 = _clone(tmp_path, "w1", origin)
    _presearch(w1, "2026-12-10", [("Aaa Game", 1)])
    sync.push("2026-12-10", w1)
    # corrupt the published log
    blob = subprocess.run(["git", "--git-dir", str(origin), "hash-object", "-w", "--stdin"], input="{broken", capture_output=True, text=True, check=True).stdout.strip()
    tree = subprocess.run(["git", "--git-dir", str(origin), "mktree"], input=f"100644 blob {blob}\t{sync.FILE_IN_BRANCH}\n", capture_output=True, text=True, check=True).stdout.strip()
    parent = _git(origin, "rev-parse", sync.BRANCH)
    bad = _git(origin, "commit-tree", tree, "-p", parent, "-m", "corrupt")
    _git(origin, "update-ref", f"refs/heads/{sync.BRANCH}", bad)
    w2 = _clone(tmp_path, "w2", origin)
    _presearch(w2, DATE, [("Ccc Game", 2)])
    with pytest.raises(sync.tri.RecordLogError):
        sync.push(DATE, w2)
    assert _git(origin, "rev-parse", sync.BRANCH) == bad                    # nothing was pushed over it


def test_the_sync_never_force_pushes_and_the_local_copy_is_ignored():
    src = (ROOT / "scripts" / "record_search_log_sync.py").read_text(encoding="utf-8")
    assert '"--force"' not in src and '"-f"' not in src and "--force-with-lease" not in src and "+refs/heads" in src   # only the fetch refspec uses '+'
    assert "research/daily-guides/record-search-log.json" in (ROOT / ".gitignore").read_text(encoding="utf-8")
